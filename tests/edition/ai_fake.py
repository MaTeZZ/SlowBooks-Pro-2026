"""/api/edition/ai and /api/edition/ask as the contract has them, with the
upstream AI addresses the same screens use, kept in memory for the screens'
tests. What the server itself does is tested against the server."""

import json
from urllib.parse import urlsplit

KEYED = [
    {"key": "anthropic", "label": "Anthropic Claude", "docs_url": "https://keys.example.test/", "free_tier_hint": "Paid only"},
    {"key": "openai", "label": "OpenAI", "docs_url": "https://keys.example.test/", "free_tier_hint": "Paid only"},
]
LOCAL = {"key": "local", "label": "AI on this computer or network", "docs_url": "", "free_tier_hint": ""}
WINDOWS_INSTALL = "irm https://claude.ai/install.ps1 | iex"


class AI:
    def __init__(self, provider="", model="", **more):
        self.off, self.books, self.consent, self.limit, self.spent, self.pages = False, "own", None, "25", "1.24", False
        self.assistant_photos, self.assistant, self.page_cost = False, "", "A page costs about 2 cents."
        self.config = {"provider": provider, "model": model, "cloudflare_account_id": "", "worker_url": "", "endpoint_url": "",
                       "has_api_key": bool(provider and provider != "local"), "api_key_provider": provider if provider != "local" else "openai"}
        self.local = {"url": "", "scope": "computer", "server": False, "allowed": True, "key": False}
        self.locked = {}  # {address: the key its program asks for}
        self.prepares = provider != "local"
        self.why = "No AI is connected yet."
        self.found = [{"name": "Ollama", "url": "http://127.0.0.1:11434", "models": ["qwen3:14b", "qwen3:32b"], "version": "0.12.3"},
                      {"name": "LM Studio", "url": "http://127.0.0.1:1234", "models": ["gemma-3-12b"], "version": None}]
        self.test = (200, {"insights": True, "ask": False, "seconds": 9, "sentence": "Good for AI Insights. Too small for questions."})
        self.code = {"here": True, "warn": [], "lines": [
            {"key": "installed", "ok": True, "text": "Claude Code is installed."},
            {"key": "current", "ok": True, "text": "Version 2.1.317 is new enough."},
            {"key": "signed_in", "ok": None, "text": "Claude Code did not say whether you are signed in. Copy this line into PowerShell and press Enter.", "do": {"label": "Copy the start line", "command": "claude"}},
            {"key": "connected", "ok": False, "text": "Claude Code is not connected to these books yet. Press Connect."}], "call": "claude"}
        self.answer = lambda body: (200, {"answer": "You spent **$412.10** on fuel.", "used": [{"tool": "expenses", "words": "expenses by category, November 2026"}],
                                          "where_text": self.state()["where_text"], "as_of": "2026-12-24"})
        self.look = (200, {"models": ["gemma3:27b"]})
        self.restored = False
        self.made = None  # where an analysis says it was made, when not where the page thinks
        self.refuse = {}  # "METHOD path": (status, sentence)
        self.calls = []   # (method, path, body) of what was sent
        self.__dict__.update(more)

    def state(self):
        provider = self.config["provider"]
        if provider != "local" and not self.config["has_api_key"]:
            provider = ""  # a company without a key helps nobody
        label = next((p["label"] for p in [*KEYED, LOCAL] if p["key"] == provider), "")
        where = {"": "", "local": "computer" if self.local["scope"] == "computer" else "network"}.get(provider, "provider")
        text = {"": "", "computer": "Stays on this computer", "network": "Stays on your network"}.get(where, f"Sent to {label}")
        ready = bool(provider and self.config["model"]) and not self.off
        model = self.config["model"] if provider else ""
        why = "All AI is turned off." if self.off else self.why
        if ready and self.books == "client" and not self.consent and provider != "local":
            ready, why = False, "These are a client's books. Note the client's yes first."
        prepares = ready and (provider != "local" or self.prepares)
        quiet = "" if prepares else why if not ready else "This AI answers questions, but it has not shown that it can prepare entries. An administrator can try it under Settings, Connections, AI."
        return {"prepares": prepares, "prepares_why": quiet, "off": self.off, "books": self.books, "consent": self.consent, "provider": provider, "model": model, "label": label, "restored": self.restored,
                "where": where, "where_text": text, "month": {"spent": self.spent, "limit": f"{float(self.limit):.2f}", "requests": 14, "estimated": False},
                "ready": ready, "pages": self.pages, "assistant_photos": self.assistant_photos, "assistant": self.assistant, "page_cost": self.page_cost, "why": "" if ready else why, "providers": [*KEYED, LOCAL], "local": self.local, "admin": True}

    def handle(self, route):
        req, path = route.request, urlsplit(route.request.url).path.removeprefix("/api")
        body = json.loads(req.post_data) if req.post_data else None
        if req.method != "GET" and path != "/analytics/ai-models":  # upstream's form lists models as it opens
            self.calls.append((req.method, path, body))
        status, said = self._refused(req.method, path) or self._answer(req.method, path, body)
        route.fulfill(status=status, json=said)

    def _wants(self, url, typed):
        """What a program that asks for a key says to another one, or None."""
        wanted, sent = self.locked.get(url), typed or (self.local["key"] if url == self.local["url"] else "")
        if not wanted or sent == wanted:
            return None
        return {"models": [], "wants_key": True, "sentence": "This AI did not accept the key." if sent else "This AI wants a key. Type it here."}

    def _refused(self, method, path):
        no = self.refuse.get(f"{method} {path}")
        return no and (no[0], {"detail": no[1]})

    def _answer(self, method, path, body):
        if path == "/edition/ai":
            if method == "PUT":
                if body.get("local_url") not in (None, self.local["url"]):
                    self.local["key"] = False
                for key, value in body.items():
                    if key == "local_api_key":
                        self.local["key"] = value or False
                    elif key == "local_on_server":
                        self.local["allowed"] = value
                    elif key.startswith("local_"):
                        self.local[key.removeprefix("local_")] = value
                    else:
                        setattr(self, {"month_limit": "limit"}.get(key, key), value)
                self.restored = self.restored and self.off
            state = self.state()
            return 200, state | {"local": self.local | {"key": bool(self.local["key"])}}
        if path == "/edition/ai/claude-code":
            return 200, self.code
        if path == "/edition/ai/local/find":
            return 200, [{**f, "models": [], **self._wants(f["url"], "")} if self._wants(f["url"], "") else f for f in self.found]
        if path == "/edition/ai/local/look":
            mine = next((f["models"] for f in self.found if f["url"] == body["url"]), None)
            return (200, no) if (no := self._wants(body["url"], body.get("local_api_key"))) else self.look if mine is None else (200, {"models": mine})
        if path == "/edition/ai/local/test":
            if no := self._wants(body["url"], body.get("local_api_key")):
                return 200, no
            if body["url"] == self.local["url"] and body["model"] == self.config["model"]:
                self.prepares = bool(self.test[1].get("prepare"))
            return self.test
        if path == "/edition/ask":
            return self.answer(body)
        if path == "/analytics/ai-config":
            if method == "PUT":
                self.config.update({k: v for k, v in body.items() if k != "api_key"})
                if "api_key" in body:
                    self.config["api_key_provider"] = body["provider"] if body["api_key"] else ""
                self.config["has_api_key"] = bool(self.config["provider"]) and self.config["provider"] == self.config["api_key_provider"]
            return 200, self.config | {"providers": [*KEYED, LOCAL]}
        if path == "/analytics/ai-models":
            return 200, {"provider": body["provider"], "provider_label": "x", "models": [{"id": "gemma3:27b"}]}
        if path == "/analytics/ai-actions":
            return 200, {"groups": [{"category": "Money", "actions": [{"key": "cash", "label": "Cash this month", "uses_period": True}]}]}
        if path.startswith("/analytics/ai-actions/"):
            return 200, {"label": "Cash this month", "provider": self.config["provider"], "model": self.config["model"], "analysis": "- Cash is up.", "where_text": self.made or self.state()["where_text"]}
        if path == "/analytics/ai-insights":
            return 200, {"insights": "- Fuel is up.", "provider_label": self.state()["label"], "model": self.config["model"], "generated_at": "2026-12-24", "cached": False,
                         "where_text": self.made or self.state()["where_text"]}
        raise AssertionError((method, path))

    def on(self, page):
        for address in ("edition/ai", "edition/ai/**", "edition/ask", "analytics/ai-*", "analytics/ai-*/*", "analytics/ai-insights?*", "analytics/ai-actions/*"):
            page.route(f"**/api/{address}", self.handle)
