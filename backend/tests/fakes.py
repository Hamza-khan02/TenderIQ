"""Fake Anthropic clients for offline tests (no network, no API key)."""
from __future__ import annotations

import json
from types import SimpleNamespace


def usage(inp=1000, out=200, read=0, write=0):
    return SimpleNamespace(input_tokens=inp, output_tokens=out, cache_read_input_tokens=read,
                           cache_creation_input_tokens=write)


def text_message(text: str, stop_reason: str = "end_turn", model: str = "claude-opus-5-5"):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], usage=usage(),
                           stop_reason=stop_reason, model=model)


class FakeExtractionClient:
    """Answers structured-output requests. ``answers`` maps field name -> (value, evidence).

    CPV requests get ``cpv_codes``; lot requests get translations prefixed with ``EN:``.
    """

    def __init__(self, answers: dict | None = None, cpv_codes=("45233120",), stop_reason="end_turn",
                 raw_text: str | None = None, error: Exception | None = None):
        self.answers = answers or {}
        self.cpv_codes = list(cpv_codes)
        self.stop_reason = stop_reason
        self.raw_text = raw_text
        self.error = error
        self.calls: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        if self.raw_text is not None:
            return text_message(self.raw_text, self.stop_reason)
        schema = kwargs["output_config"]["format"]["schema"]
        props = schema.get("properties", {})
        if "cpv_codes" in props:
            answer = {"cpv_codes": self.cpv_codes, "reason": "test"}
        elif "lots" in props:
            payload = json.loads(kwargs["messages"][0]["content"].split("Lots (JSON):\n", 1)[1])
            answer = {"lots": [{"index": lot["index"],
                                "lot_title_english": f"EN: {lot['lot_title']}" if lot.get("lot_title") else None,
                                "lot_description_english": "EN: description" if lot.get("lot_description") else None}
                               for lot in payload]}
        else:
            fields = props["fields"]["properties"]
            answer = {"fields": {name: {"value": self.answers.get(name, (None, None))[0],
                                        "evidence": self.answers.get(name, (None, None))[1]} for name in fields}}
        return text_message(json.dumps(answer), self.stop_reason)


class FakeStream:
    def __init__(self, message, texts):
        self._message = message
        self._texts = texts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for text in self._texts:
            yield SimpleNamespace(type="text", text=text)

    def get_final_message(self):
        return self._message


class FakeChatClient:
    """Scripted streaming client for the chat loop: a list of (texts, content_blocks, stop_reason)."""

    def __init__(self, script: list[tuple[list[str], list, str]]):
        self.script = list(script)
        self.calls: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kwargs):
        # snapshot the messages: the loop appends to the same list after the call
        self.calls.append({**kwargs, "messages": json.loads(json.dumps(kwargs["messages"], default=_dump))})
        texts, blocks, stop = self.script.pop(0)
        content = [SimpleNamespace(type="text", text="".join(texts))] if texts else []
        content += blocks
        message = SimpleNamespace(content=content, usage=usage(500, 50), stop_reason=stop, model="claude-opus-5-5")
        return FakeStream(message, texts)


def tool_use(name: str, args: dict, block_id: str = "toolu_1"):
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=args)


def _dump(obj):
    return getattr(obj, "__dict__", str(obj))
