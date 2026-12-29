"""Stand-ins for the AI programs, for tests. Not tests themselves.

LocalAI is a real server on this computer that speaks /v1 as Ollama and LM
Studio do, and Ollama's way of refusing what is not JSON. far_away() catches
whatever the app sends to an address that is not on this computer: nothing in
the tests leaves it.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

THINKING = "<think>\nThe total is $9,999.99? No, let me read again.\n</think>\n\n"


def said(text, tool=None, usage=(120, 30), **more) -> dict:
    """An answer in OpenAI's form."""
    message = {"role": "assistant", "content": text}
    if tool:
        name, arguments = tool
        message.update(content=None, tool_calls=[{"id": "call_x", "type": "function", "function": {"name": name, "arguments": arguments}}])
    body = {"id": "c1", "object": "chat.completion", "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if tool else "stop"}], **more}
    if usage:
        body["usage"] = {"prompt_tokens": usage[0], "completion_tokens": usage[1], "total_tokens": sum(usage)}
    return body


ENTRY = {"customer": "Harbor Paper", "lines": [{"description": "Consulting", "quantity": 3, "rate": 95}, {"description": "Boxes of paper", "quantity": 2, "rate": 41.5}]}


def good_model(body: dict) -> dict:
    """Does the tasks of the trial as a good model does."""
    last = body["messages"][-1]
    if last["role"] == "tool":
        return said("The balance of Checking is $7,316.40.")
    if any(t["function"]["name"] == "propose_invoice" for t in body.get("tools") or []):
        return said(None, tool=("propose_invoice", json.dumps(ENTRY)))
    if body.get("tools"):
        return said(None, tool=("account_balance", '{"account": "Checking"}'))
    asks = last["content"]
    if "total due" in asks:
        return said("The total due is $1,284.50.")
    if "add up" in asks:
        return said("$475.05")
    if "April" in asks:
        return said("I do not know.")
    return said("ok")


def ollamas(answer=None):
    """The same model at Ollama's own /api/chat, which takes and gives a
    call's arguments as an object."""

    def chat(body):
        for m in body["messages"]:
            if not isinstance(m["content"], str) or any(not isinstance(c["function"]["arguments"], dict) for c in m.get("tool_calls") or []):
                return 400, {"error": "json: cannot unmarshal"}
        got = (answer or good_model)(body)
        if not isinstance(got, dict) or "choices" not in got:
            return got
        m = got["choices"][0]["message"]
        calls = [{"function": {"name": c["function"]["name"], "arguments": json.loads(c["function"]["arguments"])}} for c in m.get("tool_calls") or []]
        return {"model": body["model"], "message": {"role": "assistant", "content": m["content"] or "", **({"tool_calls": calls} if calls else {})},
                "done": True, "done_reason": "stop", "prompt_eval_count": 120, "eval_count": 30}  # fmt: skip

    return chat


class LocalAI:
    """`answer(body)` gives a dict (sent as JSON), bytes (sent as they are),
    or (status, dict or bytes[, headers]). `own` are the program's addresses
    beside /v1: {"/api/chat": an answer(body), or what is sent}. With a `key`
    it answers 401 to whoever does not send it, in the words of `no`."""

    def __init__(self, answer=good_model, models=("qwen3:14b", "gpt-oss:120b-cloud", "nomic-embed-text"), strict=True, version="0.12.3", own=None, key=None, no=None):
        self.answer, self.models, self.strict, self.version, self.own = answer, models, strict, version, own or {}
        self.key, self.no = key, no or (401, {"error": {"message": "Invalid API Key", "type": "authentication_error"}})
        self.seen: list = []  # (method, path, headers, body)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.seen.append(("GET", self.path, dict(self.headers), None))
                if outer.shut(self.headers):
                    return self._send(outer.no)
                if self.path == "/v1/models":
                    return self._send({"object": "list", "data": [{"id": m, "object": "model", "created": 1, "owned_by": "library"} for m in outer.models]})
                if self.path in outer.own:
                    return self._send(outer.own[self.path])
                if self.path == "/api/version" and outer.version:
                    return self._send({"version": outer.version})
                self._send((404, {"error": "not found"}))

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append(("POST", self.path, dict(self.headers), body))
                if outer.shut(self.headers):
                    return self._send(outer.no)
                if self.path in outer.own:
                    what = outer.own[self.path]
                    return self._send(what(body) if callable(what) else what)
                if self.path == "/api/chat" and outer.version:
                    return self._send(ollamas(outer.answer)(body))
                if self.path != "/v1/chat/completions":
                    return self._send((404, {"error": {"message": "404 page not found"}}))
                if outer.strict:  # as Ollama reads a tool call that is handed back
                    for message in body["messages"]:
                        for call in message.get("tool_calls") or []:
                            try:
                                assert isinstance(json.loads(call["function"]["arguments"]), dict)
                            except (ValueError, AssertionError):
                                return self._send((400, {"error": {"message": "invalid tool call arguments"}}))
                self._send(outer.answer(body))

            def _send(self, what):
                status, what, headers = (what + ({},))[:3] if isinstance(what, tuple) else (200, what, {})
                raw = what if isinstance(what, bytes) else json.dumps(what).encode()
                try:
                    self.send_response(status)
                    for k, v in {"Content-Type": "application/json", "Content-Length": str(len(raw)), **headers}.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass  # the app did not wait

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = f"http://localhost:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def shut(self, headers) -> bool:
        return self.key is not None and headers.get("Authorization") != f"Bearer {self.key}"

    def keys(self) -> list:
        """What each request brought along: a key, or None."""
        return [{k.lower(): v for k, v in headers.items()}.get("authorization") for _, _, headers, _ in self.seen]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def slowly(seconds, then=good_model):
    def answer(body):
        time.sleep(seconds)
        return then(body)

    return answer


class FarAway:
    """What went to the internet, and what comes back: `answer(request)` gives
    an httpx.Response or raises."""

    def __init__(self):
        self.seen: list = []
        self.answer = lambda request: httpx.Response(200, json=provider_says(request))


def provider_says(request) -> dict:
    """A small answer of the provider asked, in its own form."""
    host = request.url.host
    if request.method == "GET":
        if "generativelanguage" in host:
            return {"models": [{"name": "models/m-1", "supportedGenerationMethods": ["generateContent"]}]}
        if host == "api.x.ai":
            return {"models": [{"id": "m-1"}]}
        if host == "api.cloudflare.com":
            return {"result": [{"name": "m-1"}]}
        return {"data": [{"id": "m-1"}]}
    if host == "api.anthropic.com":
        return {"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 500}}
    if "generativelanguage" in host:
        return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}], "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 200, "thoughtsTokenCount": 300}}
    return said("ok", usage=(1000, 200))


def far_away(monkeypatch) -> FarAway:
    """Below every client: nothing gets past it."""
    far, real = FarAway(), httpx.HTTPTransport.handle_request

    def handle(self, request):
        if request.url.host in ("127.0.0.1", "::1"):
            return real(self, request)
        request.read()
        far.seen.append(request)
        answer = far.answer(request)
        answer.request = request
        return answer

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return far
