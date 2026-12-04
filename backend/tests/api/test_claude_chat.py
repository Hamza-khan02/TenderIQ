"""Claude mode end to end with fake Anthropic clients: tool loop, streaming, usage, fallback."""
import json

import anthropic
import httpx2
import pytest
from fastapi.testclient import TestClient

from app.chat import claude_chat
from app.config import get_config
from app.llm import claude_client
from app.main import app
from tests.api.test_api import send
from tests.fakes import FakeChatClient, FakeExtractionClient, tool_use

pytestmark = pytest.mark.gold


@pytest.fixture()
def claude_mode(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "ai_mode", "claude")
    monkeypatch.setattr(cfg, "llm_cache", False)
    extraction = FakeExtractionClient(cpv_codes=["42122000"])
    monkeypatch.setattr(claude_client, "_client_singleton", extraction)
    return extraction


def test_claude_calls_extract_tool_and_streams(claude_mode, monkeypatch, gold_records):
    raw = next(r for r in gold_records if r.raw.script_name == "in_ireps_spn").raw
    with TestClient(app) as client:
        chat = client.post("/api/chats", json={}).json()
        upload = client.post("/api/uploads", data={"chat_id": chat["id"]},
                             files={"file": ("in_ireps_spn_2026-01-29.json",
                                             json.dumps([{k: getattr(raw, k) for k in ("notice_text", "notice_url",
                                                         "attachments", "script_name", "crawled_at")}]),
                                             "application/json")}).json()
        fake_chat = FakeChatClient([
            (["Extracting it now."], [tool_use("extract_tender", {"upload_id": upload["id"]})], "tool_use"),
            (["Done: the tender is ", "ready."], [], "end_turn"),
        ])
        monkeypatch.setattr(claude_chat, "get_anthropic_client", lambda: fake_chat)
        events, text = send(client, chat["id"], "Extract this tender", [upload["id"]])

    assert "Extracting it now." in text and "ready." in text
    names = [e for e, _ in events]
    assert "tool" in names and "result" in names and names[-1] == "done"
    result = next(d["result"] for e, d in events if e == "result")
    assert result["mode"] == "claude" and "cpvs" in result["ai_fields"]
    assert result["usage"]["calls"] >= 1

    first_call, second_call = fake_chat.calls
    assert first_call["model"] == get_config().chat_model
    assert first_call["fallbacks"] == "default" and first_call["cache_control"] == {"type": "ephemeral"}
    assert {t["name"] for t in first_call["tools"]} == {"extract_tender", "extract_batch", "get_result_field"}
    assert upload["id"] in first_call["messages"][-1]["content"]          # the upload note reached Claude
    tool_result = second_call["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and "result_id" in tool_result["content"]

    from app.api.routes import usage
    assert usage(chat["id"])["chat"]["calls"] == 2


def test_tool_rejects_foreign_upload(claude_mode, monkeypatch):
    with TestClient(app) as client:
        chat = client.post("/api/chats", json={}).json()
        fake_chat = FakeChatClient([
            ([], [tool_use("extract_tender", {"upload_id": "not-mine"})], "tool_use"),
            (["Sorry, I couldn't find that file."], [], "end_turn"),
        ])
        monkeypatch.setattr(claude_chat, "get_anthropic_client", lambda: fake_chat)
        events, text = send(client, chat["id"], "extract upload not-mine")
    tool_result = fake_chat.calls[1]["messages"][-1]["content"][0]
    assert tool_result.get("is_error") and "unknown upload_id" in tool_result["content"]
    assert not any(e == "result" for e, _ in events)


def test_falls_back_when_claude_unreachable(claude_mode, monkeypatch):
    class Broken:
        def __init__(self):
            self.beta = self

        @property
        def messages(self):
            return self

        def stream(self, **kwargs):
            raise anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com"))

    monkeypatch.setattr(claude_chat, "get_anthropic_client", lambda: Broken())
    with TestClient(app) as client:
        chat = client.post("/api/chats", json={}).json()
        events, text = send(client, chat["id"], "hello")
    notices = [d["message"] for e, d in events if e == "notice"]
    assert notices and "built-in assistant" in notices[0]
    assert "72 fields" in text
