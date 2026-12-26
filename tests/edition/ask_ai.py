"""A stand-in AI for the question box. It speaks each provider's own format,
is as strict about it as the real ones, and answers by a script: a list of
turns, each a text or a list of (tool, arguments)."""

import json

import httpx
import pytest

from app import edition
from app.routes import analytics
from app.services import ai_service

KEY = "sk-test-not-a-real-key"
WIRES = {"openai": "openai", "anthropic": "anthropic", "gemini": "gemini", "local": "openai"}
LOCAL = "http://127.0.0.1:11434/v1/chat/completions"


class AI:
    def __init__(self, provider: str):
        self.provider, self.wire = provider, WIRES[provider]
        self.turns, self.asked, self.answers, self.status = [], [], [], 200

    def plays(self, *turns):
        self.turns = list(turns)
        return self

    def client(self, _timeout):
        return httpx.Client(transport=httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.asked.append(body)
        self.answers = getattr(self, "_read_" + self.wire)(body)
        if self.status != 200:
            return httpx.Response(self.status, text=f"<html>no, not with {KEY}</html>")
        turn = self.turns[min(len(self.asked), len(self.turns)) - 1]
        if callable(turn):
            turn = turn(self)
        if isinstance(turn, httpx.Response):
            return turn
        text, calls = (turn, []) if isinstance(turn, str) else ("", turn)
        return httpx.Response(200, json=getattr(self, "_say_" + self.wire)(text, calls))

    @property
    def told(self) -> dict:
        """The tool's last answer, as this AI got it."""
        return self.answers[-1]

    # what each provider refuses, and the tools' answers it was sent

    def _read_openai(self, body):
        waiting, found = [], []
        assert body["messages"][0]["role"] == "system"
        for m in body["messages"]:
            if m["role"] == "tool":
                assert m["tool_call_id"] == waiting.pop(0)
                found.append(json.loads(m["content"]))
                continue
            assert not waiting, "a call was left without an answer"
            for c in m.get("tool_calls") or []:
                assert isinstance(json.loads(c["function"]["arguments"]), dict)  # Ollama reads it
                waiting.append(c["id"])
        assert not waiting and body["tools"] and "tool_choice" not in body
        self.system = body["messages"][0]["content"]
        return found

    def _read_anthropic(self, body):
        found, last = [], "assistant"
        for m in body["messages"]:
            assert m["role"] != last, "the turns alternate"
            last = m["role"]
            if isinstance(m["content"], str):
                continue
            if m["role"] == "assistant":
                assert m["content"][0] == {"type": "thinking", "thinking": "hm", "signature": "s1g"}
                ids = [b["id"] for b in m["content"] if b["type"] == "tool_use"]
            else:
                assert [b["tool_use_id"] for b in m["content"]] == ids
                found += [json.loads(b["content"]) for b in m["content"]]
        self.system = body["system"]
        return found

    def _read_gemini(self, body):
        found = []
        for n, m in enumerate(body["contents"]):
            assert m["role"] == ("model" if n % 2 else "user")
            calls = [p for p in m["parts"] if "functionCall" in p]
            if calls:
                assert calls[0]["thoughtSignature"] == "s1g"  # Gemini 3 refuses a call without it
                assert len(calls) == sum("functionResponse" in p for p in body["contents"][n + 1]["parts"])
            found += [p["functionResponse"]["response"]["result"] for p in m["parts"] if "functionResponse" in p]
        self.system = body["systemInstruction"]["parts"][0]["text"]
        return found

    # its own turns

    def _say_openai(self, text, calls):
        made = [
            {"id": f"id{len(self.asked)}-{n}", "type": "function",
             "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}
            for n, (name, args) in enumerate(calls)
        ]  # fmt: skip
        return {"choices": [{"message": {"role": "assistant", "content": text or None, "tool_calls": made or None}, "finish_reason": "stop"}]}

    def _say_anthropic(self, text, calls):
        blocks = [{"type": "thinking", "thinking": "hm", "signature": "s1g"}]
        blocks += [{"type": "text", "text": text}] if text else []
        blocks += [{"type": "tool_use", "id": f"id{len(self.asked)}-{n}", "name": name, "input": args} for n, (name, args) in enumerate(calls)]
        return {"content": blocks, "stop_reason": "tool_use" if calls else "end_turn"}

    def _say_gemini(self, text, calls):
        parts = [{"text": text}] if text else []
        parts += [{"functionCall": {"name": name, "args": args}, **({"thoughtSignature": "s1g"} if n == 0 else {})} for n, (name, args) in enumerate(calls)]
        return {"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}]}


class Use:
    """app.edition.ai_use, as far as the question box knows it."""

    def __init__(self):
        self.now = {"off": False, "ready": True, "why": None, "where_text": "Stays on this computer"}

    def state(self):
        return self.now


@pytest.fixture(params=list(WIRES))
def any_ai(request, monkeypatch):
    yield chosen(request.param, monkeypatch)


@pytest.fixture
def ai(monkeypatch):
    yield chosen("openai", monkeypatch)


def chosen(provider: str, monkeypatch) -> AI:
    """The books' AI is this one from now on."""
    fake = AI(provider)
    fake.use = Use()
    monkeypatch.setattr(edition, "ai_use", fake.use, raising=False)
    monkeypatch.setattr(ai_service, "_hardened_client", fake.client)
    config = {"provider": provider, "model": "a-model", "api_key": KEY}
    monkeypatch.setattr(analytics, "_read_ai_config", lambda _db: config)
    if provider == "local":  # another part makes it; here it is upstream's custom one at an address of its own
        spec = ai_service.ProviderSpec(key="local", label="AI on this computer", wire_format="openai", docs_url="", free_tier_hint="")
        monkeypatch.setitem(ai_service.PROVIDERS, "local", spec)
        monkeypatch.setattr(ai_service, "build_request", lambda _p, key, model, system, user, *_: ai_service._openai_style_request(LOCAL, key, model, system, user))
        monkeypatch.setattr(ai_service, "_check_outbound_url", lambda _p, url: url)
    return fake
