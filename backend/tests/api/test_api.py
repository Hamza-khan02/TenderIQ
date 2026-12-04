"""HTTP + SSE behaviour, rules-only mode (free, offline)."""
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.config import get_config
from app.engine import validate_record
from app.main import app


def sse(response):
    events, text, event = [], "", None
    for line in response.iter_lines():
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: "):
            data = json.loads(line[6:])
            if event == "token":
                text += data["text"]
            else:
                events.append((event, data))
    return events, text


def send(client, chat_id, text="", upload_ids=()):
    with client.stream("POST", f"/api/chats/{chat_id}/messages", json={"text": text, "upload_ids": list(upload_ids)}) as r:
        assert r.status_code == 200
        return sse(r)


def five(raw) -> dict:
    return {k: getattr(raw, k) for k in ("notice_text", "notice_url", "attachments", "script_name", "crawled_at")}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_health(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok" and body["schema_fields"] == 72 and body["ai_mode"] == "rules"
    assert "in_ireps_spn" in body["script_names"]
    assert "ANTHROPIC" not in json.dumps(body)


def test_chat_crud(client):
    chat = client.post("/api/chats", json={}).json()
    assert chat["title"] == "New chat"
    assert any(c["id"] == chat["id"] for c in client.get("/api/chats").json())
    renamed = client.patch(f"/api/chats/{chat['id']}", json={"title": "Renamed"}).json()
    assert renamed["title"] == "Renamed"
    assert client.delete(f"/api/chats/{chat['id']}").status_code == 204
    assert client.get(f"/api/chats/{chat['id']}").status_code == 404


def test_help_when_no_content(client):
    chat = client.post("/api/chats", json={}).json()
    events, text = send(client, chat["id"], "hi, what can you do?")
    assert "72 fields" in text
    assert [e for e, _ in events][-1] == "done"


@pytest.mark.gold
def test_paste_html_asks_for_url_then_extracts(client, gold_records):
    raw = next(r for r in gold_records if r.raw.script_name == "in_ireps_spn").raw
    chat = client.post("/api/chats", json={}).json()
    events, text = send(client, chat["id"], "Extract this tender and generate all 72 JSON fields.\n" + raw.notice_text)
    question = next(d["question"] for e, d in events if e == "question")
    assert question["fields"] == ["notice_url"]
    assert not any(e == "result" for e, _ in events)

    events, text = send(client, chat["id"], f"The URL is {raw.notice_url}")
    stages = [d["stage"] for e, d in events if e == "stage"]
    assert stages[:2] == ["detecting", "rules"] and "validating" in stages
    result = next(d["result"] for e, d in events if e == "result")
    assert result["field_count"] == 72 and result["script_name"] == "in_ireps_spn"
    assert result["status"] in ("valid", "review") and "Rules-only mode" in text

    download = client.get(f"/api/results/{result['result_id']}/download")
    assert download.status_code == 200 and "attachment" in download.headers["content-disposition"]
    record = {k: v for k, v in download.json().items() if k != "_review"}
    assert validate_record(record) == [] if result["schema_valid"] else True

    history = client.get(f"/api/chats/{chat['id']}").json()
    assert [m["role"] for m in history["messages"]] == ["user", "assistant", "user", "assistant"]
    assert history["messages"][-1]["results"][0]["result_id"] == result["result_id"]
    assert history["title"] != "New chat"


@pytest.mark.gold
def test_five_input_files_and_typed_values(client, gold_records):
    raw = next(r for r in gold_records if r.raw.script_name == "in_ireps_spn").raw
    chat = client.post("/api/chats", json={}).json()
    ids = []
    for name, body in (("notice_text", raw.notice_text), ("notice_url.txt", raw.notice_url),
                       ("script_name", "in_ireps_spn"), ("crawled_at", "30/01/2026 10:30")):
        up = client.post("/api/uploads", data={"chat_id": chat["id"]}, files={"file": (name, body, "text/plain")}).json()
        assert up["kind"] == ("notice" if name == "notice_text" else "field"), up
        ids.append(up["id"])
    events, text = send(client, chat["id"], "extract this tender", ids)
    assert not any(e == "question" for e, _ in events)
    result = next(d["result"] for e, d in events if e == "result")
    assert result["field_count"] == 72 and result["script_name"] == "in_ireps_spn"
    assert result["record"]["crawled_at"] == "2026-01-30T10:30:00+00:00"
    assert result["notice_url"] == raw.notice_url
    assert any(e == "notice" and "Using your values" in d["message"] for e, d in events)

    # the same, typed in one message
    chat = client.post("/api/chats", json={}).json()
    events, text = send(client, chat["id"], f"script_name: in_ireps_spn\nnotice_url: {raw.notice_url}\n"
                                            f"crawled_at: 2026-01-29T22:57:59Z\nnotice_text: {raw.notice_text}")
    result = next(d["result"] for e, d in events if e == "result")
    assert result["record"]["crawled_at"] == "2026-01-29T22:57:59+00:00" and result["notice_url"] == raw.notice_url

    # values without a notice: the assistant says what it has and asks for the notice
    chat = client.post("/api/chats", json={}).json()
    events, text = send(client, chat["id"], "script_name: in_ireps_spn\ncrawled_at: tomorrow-ish")
    assert "no notice to apply them to" in text and "crawled_at" in text and not any(e == "result" for e, _ in events)


@pytest.mark.gold
def test_upload_scraper_json_and_batch_zip(client, gold_records):
    gb = [r for r in gold_records if r.raw.script_name == "gb_findtenserv_ca"][:3]
    payload = json.dumps([five(r.raw) for r in gb] + [five(gb[0].raw)])         # one duplicate
    chat = client.post("/api/chats", json={}).json()
    up = client.post("/api/uploads", data={"chat_id": chat["id"]},
                     files={"file": ("gb_findtenserv_ca_2026-01-27.json", payload, "application/json")}).json()
    assert up["kind"] == "batch" and up["summary"]["records"] == 4
    events, text = send(client, chat["id"], "process these", [up["id"]])
    final = [d["batch"] for e, d in events if e == "batch"][-1]
    assert final["status"] == "done" and final["total"] == 3 and final["duplicates"] == 1
    assert final["valid"] + final["review"] == 3 and final["download_ready"]
    zipped = client.get(f"/api/batches/{final['id']}/download")
    names = zipfile.ZipFile(io.BytesIO(zipped.content)).namelist()
    assert "summary.json" in names and any(n.startswith(("valid/", "review/")) for n in names)
    assert "Processed **3 records**" in text


def test_upload_rejections(client, monkeypatch):
    bad = client.post("/api/uploads", files={"file": ("evil.exe", b"MZ", "application/octet-stream")})
    assert bad.status_code == 415
    monkeypatch.setattr(get_config(), "max_upload_mb", 0.0001)
    big = client.post("/api/uploads", files={"file": ("big.html", b"<p>" * 200, "text/html")})
    assert big.status_code == 413


@pytest.mark.gold
def test_direct_extract_endpoint(client, gold_records):
    raw = next(r for r in gold_records if r.raw.script_name == "in_mahatenders_ca").raw
    body = client.post("/api/extract", json=five(raw)).json()
    assert body["field_count"] == 72 and body["output"]["script_name"] == "in_mahatenders_ca"
    assert client.post("/api/extract", json={"notice_text": "", "script_name": "x"}).status_code == 422


def test_usage_endpoint(client):
    body = client.get("/api/usage").json()
    assert {"extractions", "chat", "total_cost_usd"} <= set(body)


def test_access_token(client, monkeypatch):
    monkeypatch.setattr(get_config(), "access_token", "s3cret")
    assert client.get("/api/chats").status_code == 401
    assert client.get("/api/chats", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/chats", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert client.get("/api/health").status_code == 200          # health stays public


def test_concurrent_turn_rejected(client):
    from app.api.routes import _chat_locks
    chat = client.post("/api/chats", json={}).json()
    lock = _chat_locks.setdefault(chat["id"], __import__("threading").Lock())
    assert client.get(f"/api/chats/{chat['id']}").json()["busy"] is False
    lock.acquire()
    try:
        r = client.post(f"/api/chats/{chat['id']}/messages", json={"text": "hello"})
        assert r.status_code == 409
        assert client.get(f"/api/chats/{chat['id']}").json()["busy"] is True     # reloads show "still processing"
    finally:
        lock.release()
