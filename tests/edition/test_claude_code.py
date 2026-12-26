"""Settings, AI: is Claude Code here, new enough, signed in and connected?

Windows and macOS are looked at from here: where the program may be is worked
out from the platform, the environment and which files exist. The last part
runs a small program in Claude Code's place, on whatever computer the tests
run on, Windows included.
"""

import inspect
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.edition import claude_code as cc
from app.main import app

PAT = r"C:\Users\Pat"
WINDOWS = {
    "USERPROFILE": PAT,
    "LOCALAPPDATA": PAT + r"\AppData\Local",
    "APPDATA": PAT + r"\AppData\Roaming",
    "PATH": r"C:\Windows\system32;C:\Windows;" + PAT + r"\AppData\Local\Microsoft\WindowsApps",
}
NATIVE = PAT + r"\.local\bin\claude.exe"
APPS = PAT + r"\AppData\Local\Microsoft\WindowsApps\claude.exe"
NPM = PAT + r"\AppData\Roaming\npm\claude.cmd"
MAC = {"HOME": "/Users/pat", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}  # as an app from the dock has it
NOW = datetime(2026, 12, 20, 15, tzinfo=timezone.utc)


def _there(*files):
    return lambda path: path.lower() in {f.lower() for f in files}


# -- where it is ---------------------------------------------------------------


def test_windows_finds_the_installers_own_and_never_the_claude_app():
    there = _there(NATIVE, APPS)
    assert cc.places("windows", WINDOWS, there) == [NATIVE]
    # the app alone: nothing that may be run, its version would open its window
    for apps in (APPS, r"C:\Program Files\WindowsApps\Claude_1.2_x64__x\claude.exe", PAT + r"\AppData\Local\AnthropicClaude\claude.exe"):
        env = {**WINDOWS, "PATH": apps.rsplit("\\", 1)[0]}
        assert cc.places("windows", env, _there(apps)) == [], apps
    assert cc.claude_app("windows", WINDOWS, _there(APPS))
    assert not cc.claude_app("windows", WINDOWS, _there(NATIVE))


def test_windows_finds_npm_and_winget_and_reads_the_path_as_windows_does():
    winget = PAT + r"\AppData\Local\Microsoft\WinGet\Links\claude.exe"
    # not on the PATH the app was started with
    assert cc.places("windows", WINDOWS, _there(NPM)) == [NPM]
    assert cc.places("windows", WINDOWS, _there(winget)) == [winget]
    quoted = {**WINDOWS, "PATH": r'"D:\My Tools";.;tools;\tools'}
    everywhere = cc.places("windows", quoted, lambda p: p != NATIVE and "npm" not in p and "WinGet" not in p)
    # a relative entry would be the folder the app happens to run in
    assert everywhere == [r"D:\My Tools\claude.exe", r"D:\My Tools\claude.cmd"]


def test_macos_and_linux():
    assert cc.places("macos", MAC, _there("/opt/homebrew/bin/claude")) == ["/opt/homebrew/bin/claude"]
    both = _there("/Users/pat/.local/bin/claude", "/usr/local/bin/claude")
    assert cc.places("macos", MAC, both) == ["/Users/pat/.local/bin/claude", "/usr/local/bin/claude"]
    assert cc.claude_app("macos", MAC, _there("/Applications/Claude.app"))
    linux = {"HOME": "/home/pat", "PATH": "/opt/x/bin::.:/usr/bin"}
    assert cc.places("linux", linux, _there("/opt/x/bin/claude", "claude", "./claude")) == ["/opt/x/bin/claude"]
    assert cc.places("linux", {}, lambda p: True)  # no home, no PATH: no crash


def test_the_line_to_copy_starts_the_one_that_was_found():
    """The installer says itself that it does not change the PATH, and an older
    Claude app on Windows answers to `claude`."""
    by_address = r'& "$env:USERPROFILE\.local\bin\claude.exe"'
    assert cc.call("windows", WINDOWS, _there(NATIVE), NATIVE) == by_address
    first = {**WINDOWS, "PATH": PAT + r"\.local\bin;" + WINDOWS["PATH"]}
    last = {**WINDOWS, "PATH": WINDOWS["PATH"] + ";" + PAT + r"\.local\bin"}
    assert cc.call("windows", first, _there(NATIVE, APPS), NATIVE) == "claude"
    assert cc.call("windows", last, _there(NATIVE, APPS), NATIVE) == by_address
    assert cc.call("windows", WINDOWS, _there(NPM), NPM) == "claude"  # npm put it on the terminal's PATH
    assert cc.call("windows", WINDOWS, _there(NPM, APPS), NPM) == f"& '{NPM}'"
    assert cc.call("macos", MAC, _there("/Users/pat/.local/bin/claude"), "/Users/pat/.local/bin/claude") == "~/.local/bin/claude"
    assert cc.call("macos", MAC, _there("/opt/homebrew/bin/claude"), "/opt/homebrew/bin/claude") == "claude"


# -- saying it -----------------------------------------------------------------


def _seen(**more):
    return {
        "platform": "windows", "state": "here", "call": "claude", "version": (2, 1, 358), "app": False, "app_answers": False,
        "signed_in": {"in": True, "how": "claude.ai"}, "keys": [], "clouds": [], **more,
    }  # fmt: skip


def _said(**more):
    return {line["key"]: line for line in cc.lines(_seen(**more))}


def test_each_step_is_a_tick_or_one_line_to_copy():
    ready = _said()
    assert [line["ok"] for line in ready.values()] == [True] * 3 and not any("do" in line for line in ready.values())
    gone = _said(state="missing", version=None)
    assert gone["installed"]["ok"] is False
    assert gone["installed"]["do"]["command"] == "irm https://claude.ai/install.ps1 | iex"
    assert "PowerShell" in gone["installed"]["text"]
    assert gone["current"]["ok"] is None and gone["signed_in"]["ok"] is None  # not known is not "no"
    mac = _said(platform="macos", state="missing", version=None)
    assert mac["installed"]["do"]["command"] == "curl -fsSL https://claude.ai/install.sh | bash"
    out = _said(signed_in={"in": False, "how": "none"}, call="~/.local/bin/claude")
    assert out["signed_in"]["ok"] is False
    assert out["signed_in"]["do"]["command"] == "~/.local/bin/claude auth login"
    unsaid = _said(signed_in={"in": None, "how": ""})
    assert unsaid["signed_in"]["ok"] is None and "/login" in unsaid["signed_in"]["text"]
    silent = _said(state="silent", version=None)
    assert [line["ok"] for line in silent.values()] == [None] * 3


def test_the_claude_app_without_claude_code_is_said():
    text = _said(state="missing", version=None, app=True)["installed"]["text"]
    assert "The Claude app is on this computer, but Claude Code is not" in text and "stays as it is" in text


def test_who_pays():
    assert cc.warnings(_seen()) == []
    key, cloud = "Claude Code will bill your API key, not your plan", "Claude Code will bill your cloud account, not your plan"
    assert cc.warnings(_seen(keys=["ANTHROPIC_API_KEY"]))[0].startswith(key)
    assert cc.warnings(_seen(clouds=["CLAUDE_CODE_USE_BEDROCK"]))[0].startswith(cloud)
    assert cc.warnings(_seen(signed_in={"in": True, "how": "api_key"}))[0].startswith(key)
    assert cc.warnings(_seen(signed_in={"in": True, "how": "third_party"}))[0].startswith(cloud)
    assert "the Claude app opens" in cc.warnings(_seen(app_answers=True))[0]


def _connected(*tokens):
    line = cc.connected([{"gone": False, **t} for t in tokens], "claude", NOW)
    return line["ok"], line["text"], line.get("do", {}).get("command")


def test_connected_means_used_in_the_last_days():
    ok, text, command = _connected()
    assert (ok, command) == (False, None) and "Press Connect" in text
    assert _connected({"used": None})[::2] == (False, "claude mcp list")
    # as SQLite gives it back: UTC, without saying so
    ok, text, command = _connected({"used": None}, {"used": NOW.replace(tzinfo=None) - timedelta(minutes=5)})
    assert (ok, command) == (True, None) and text == "Connected to these books. Last used today."
    ok, text, command = _connected({"used": NOW - timedelta(days=17)})
    assert (ok, command) == (None, "claude mcp list") and "December 3" in text
    shut = cc.connected([{"gone": False, "used": NOW}], "claude", NOW, closed="Connected, but AI is turned off here.")
    assert shut == {"key": "connected", "ok": None, "text": "Connected, but AI is turned off here."}, "a refused call is a use too"
    assert cc.connected([], closed="x")["ok"] is False, "nothing is connected"
    ok, text, _ = _connected({"used": NOW, "gone": True})
    assert ok is False and "no longer an administrator" in text


# -- the address ---------------------------------------------------------------


@pytest.fixture
def at_this_computer(client, monkeypatch):
    """An administrator signed in, in the desktop app on this computer."""
    monkeypatch.setenv("SLOWBOOKS_DESKTOP", "1")
    monkeypatch.delenv("SLOWBOOKS_SERVER_MODE", raising=False)
    monkeypatch.setattr(cc, "look", lambda: _seen())
    window = TestClient(app, client=("127.0.0.1", 5000))
    window.cookies = client.cookies
    return window


ADDRESS = "/api/edition/ai/claude-code"


def test_only_the_desktop_app_at_this_computer_is_looked_at(at_this_computer, client, monkeypatch):
    seen = at_this_computer.get(ADDRESS)
    assert seen.status_code == 200, seen.text
    assert seen.json()["here"] is True
    assert [line["key"] for line in seen.json()["lines"]] == ["installed", "current", "signed_in", "connected"]

    def never():
        raise AssertionError("looked at a computer that is not the person's")

    monkeypatch.setattr(cc, "look", never)
    away = client.get(ADDRESS).json()  # a browser somewhere else
    assert away["here"] is False and [line["key"] for line in away["lines"]] == ["installed", "connected"]
    assert away["lines"][0]["ok"] is None
    monkeypatch.setenv("SLOWBOOKS_SERVER_MODE", "1")  # the app that serves an office
    assert at_this_computer.get(ADDRESS).json()["here"] is False
    monkeypatch.delenv("SLOWBOOKS_SERVER_MODE")
    monkeypatch.delenv("SLOWBOOKS_DESKTOP")  # a server
    assert at_this_computer.get(ADDRESS).json()["here"] is False


def test_only_an_administrator_asks_and_no_token(at_this_computer, client):
    made = client.post("/api/tokens", json={"label": "AI assistant (Claude Code)", "role": "readonly"}).json()
    other = TestClient(app, client=("127.0.0.1", 5000))
    assert other.get(ADDRESS, headers={"Authorization": "Bearer " + made["token"]}).status_code == 403
    assert other.get(ADDRESS).status_code == 401
    for role in ("bookkeeper", "readonly"):
        added = client.post("/api/users", json={"username": role, "password": "test-password-123", "role": role, "display_name": role})
        assert added.status_code == 201, added.text
        person = TestClient(app, client=("127.0.0.1", 5000))
        assert person.post("/api/auth/login", json={"username": role, "password": "test-password-123"}).status_code == 200
        assert person.get(ADDRESS).status_code == 403, role


def test_connected_is_this_companys_own_token_really_used(at_this_computer, client):
    def line():
        return at_this_computer.get(ADDRESS).json()["lines"][3]

    client.post("/api/tokens", json={"label": "Web shop", "role": "readonly"})
    assert line()["ok"] is False and "do" not in line()
    made = client.post("/api/tokens", json={"label": "AI assistant (Claude Code)", "role": "readonly"}).json()
    assert line()["do"]["command"] == "claude mcp list"
    # what `claude mcp list` sends
    hello = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-code", "version": "1"}}}
    said = TestClient(app).post("/api/mcp", json=hello, headers={"Authorization": "Bearer " + made["token"], "Accept": "application/json, text/event-stream"})
    assert said.status_code == 200, said.text
    assert line()["ok"] is True
    for change, words in (({"off": True}, "AI is turned off here"), ({"off": False, "books": "client"}, "the client's yes")):
        assert client.put("/api/edition/ai", json=change).status_code == 200
        assert line()["ok"] is None and words in line()["text"] and "do" not in line()
        assert words in client.get(ADDRESS).json()["lines"][-1]["text"], "from another computer too"
    client.put("/api/edition/ai", json={"books": "own"})
    assert line()["ok"] is True
    client.put(f"/api/tokens/{made['id']}", json={"is_active": False})
    assert line()["ok"] is False


def test_upstreams_test_of_this_computer_is_still_there():
    from app.routes import auth

    assert list(inspect.signature(auth._desktop_window).parameters) == ["request"]


# -- a program in its place, on this computer ----------------------------------

STAND_IN = """
import json, os, sys, time
from pathlib import Path
said = json.loads(Path(__file__).with_name("says.json").read_text())
Path(__file__).with_name("asked.jsonl").open("a").write(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), "env": dict(os.environ), "in": sys.stdin.read()}) + "\\n")
answer = said[" ".join(sys.argv[1:])]
time.sleep(answer.get("wait", 0))
print(answer["out"])
Path(__file__).with_name("finished " + sys.argv[1]).touch()
sys.exit(answer.get("code", 0))
"""


@pytest.fixture
def computer(tmp_path, monkeypatch):
    """A home folder with a `claude` in it that says what the test wants."""
    home = tmp_path / "home folder"
    if sys.platform == "win32":  # an .exe cannot be written here; npm's is a .cmd
        program = home / "AppData" / "Roaming" / "npm" / "claude.cmd"
        start = f'@"{sys.executable}" "%~dp0stand_in.py" %*\n'
    else:
        program = home / ".local" / "bin" / "claude"
        start = f'#!/bin/sh\nexec "{sys.executable}" "$(dirname "$0")/stand_in.py" "$@"\n'
    program.parent.mkdir(parents=True)
    program.write_text(start)
    program.chmod(0o755)
    (program.parent / "stand_in.py").write_text(STAND_IN)
    for name, value in {"HOME": home, "USERPROFILE": home, "APPDATA": home / "AppData" / "Roaming", "LOCALAPPDATA": home / "AppData" / "Local"}.items():
        monkeypatch.setenv(name, str(value))
    folders = [d for d in os.environ["PATH"].split(os.pathsep) if not any((Path(d) / n).exists() for n in ("claude", "claude.exe", "claude.cmd"))]
    monkeypatch.setenv("PATH", os.pathsep.join(folders))
    for name in [*cc._KEYS, *cc._CLOUDS, "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cc, "_elsewhere", lambda platform, env, real=cc._elsewhere: [p for p in real(platform, env) if str(home) in p])
    monkeypatch.setattr(cc, "_unfinished", None)

    class Computer:
        folder = program.parent

        def says(self, version="2.1.358 (Claude Code)", status='{"loggedIn": true, "authMethod": "claude.ai"}', **more):
            answers = {"--version": {"out": version}, "auth status": {"out": status, **more}}
            (self.folder / "says.json").write_text(json.dumps(answers))
            return cc.look()

        def asked(self):
            path = self.folder / "asked.jsonl"
            return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    return Computer()


def test_it_is_run_as_the_person_would_and_given_nothing_of_ours(computer, monkeypatch, tmp_path):
    monkeypatch.setenv("PAYROLL_ENCRYPTION_SECRET", "for-this-test-only")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///books.db")
    monkeypatch.setenv("SMTP_PASSWORD", "for-this-test-only")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-for-this-test")  # what it would use in a terminal too
    seen = computer.says()
    assert (seen["state"], seen["version"], seen["signed_in"]) == ("here", (2, 1, 358), {"in": True, "how": "claude.ai"})
    assert [a["args"] for a in computer.asked()] == [["--version"], ["auth", "status"]]
    for asked in computer.asked():
        assert not {"PAYROLL_ENCRYPTION_SECRET", "DATABASE_URL", "SMTP_PASSWORD"} & set(asked["env"])
        assert asked["env"]["ANTHROPIC_API_KEY"] == "sk-ant-for-this-test"
        assert asked["env"]["CLAUDE_CONFIG_DIR"] == str(tmp_path) and "PATH" in asked["env"]
        assert os.path.samefile(asked["cwd"], Path.home()) and asked["in"] == ""


def test_an_older_one_is_not_asked_about_the_sign_in(computer):
    """Before 2.1.317 asking could sign the person out; long before, the words
    would have started a conversation."""
    seen = computer.says(version="2.1.316 (Claude Code)")
    assert [a["args"] for a in computer.asked()] == [["--version"]]
    said = {line["key"]: line for line in cc.lines(seen)}
    assert said["current"]["ok"] is False and said["current"]["do"]["command"].endswith("claude update" if sys.platform != "win32" else " update")
    assert said["signed_in"]["ok"] is None


def test_another_program_called_claude_is_not_claude_code(computer):
    assert computer.says(version="claude 1.0, a graph plotter")["state"] == "missing"
    assert [a["args"] for a in computer.asked()] == [["--version"]]


@pytest.mark.parametrize("out", ["", "not json", "[]", '"x"', "null", '{"loggedIn": "yes"}', '{"loggedIn": null}', "{", "[" * 50000])
def test_whatever_it_prints_not_known_is_not_no(computer, out):
    seen = computer.says(status=out)
    assert seen["state"] == "here" and seen["signed_in"]["in"] is None
    assert cc.lines(seen)[2]["ok"] is None


def test_signed_out_and_a_sign_in_that_has_ended(computer):
    assert computer.says(status='{"loggedIn": false, "authMethod": "none"}', code=1)["signed_in"]["in"] is False
    for ends, signed in (("2020-01-01T00:00:00.000Z", False), ("2999-01-01T00:00:00.000Z", True), (5, True), ("soon", True), ("2020-01-01", True)):
        status = json.dumps({"loggedIn": True, "authMethod": "claude.ai", "loginExpiresAt": ends})
        assert computer.says(status=status)["signed_in"]["in"] is signed, ends


def test_a_slow_sign_in_check_is_left_to_finish_and_not_asked_twice(computer, monkeypatch):
    real = cc._run
    monkeypatch.setattr(cc, "_run", lambda path, args, seconds, stop=True: real(path, args, seconds if stop else 0.2, stop))
    seen = computer.says(wait=4)
    assert seen["signed_in"]["in"] is None
    cc.look()  # the window got the focus again
    assert [a["args"] for a in computer.asked()].count(["auth", "status"]) == 1
    for _ in range(100):
        if (computer.folder / "finished auth").exists():
            break
        time.sleep(0.1)
    else:
        raise AssertionError("stopped while it was renewing the sign-in")


def test_one_that_does_not_start_or_answer_is_said_not_raised(computer, monkeypatch):
    real = cc._run
    monkeypatch.setattr(cc, "_run", lambda path, args, seconds, stop=True: real(path, args, 0.5, stop))
    (computer.folder / "stand_in.py").write_text("import time; time.sleep(60)")
    began = time.monotonic()
    assert cc.look()["state"] == "silent" and time.monotonic() - began < 30
    if sys.platform != "win32":
        (computer.folder / "claude").write_bytes(b"\x00not a program")
        assert cc.look()["state"] == "silent"


def test_a_key_that_pays_instead_of_the_plan_is_seen_and_never_shown(computer, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-for-this-test")
    monkeypatch.setenv("CLAUDE_CODE_USE_POWERSHELL_TOOL", "1")  # says nothing about who pays
    monkeypatch.setenv("CLAUDE_CODE_USE_VERTEX", "0")
    seen = computer.says()
    assert seen["keys"] == ["ANTHROPIC_API_KEY"] and seen["clouds"] == []
    assert "sk-ant" not in json.dumps([seen, cc.lines(seen), cc.warnings(seen)])
    monkeypatch.setenv("CLAUDE_CODE_USE_VERTEX", "1")
    assert computer.says()["clouds"] == ["CLAUDE_CODE_USE_VERTEX"]


@pytest.mark.skipif(sys.platform == "win32", reason="the name of a folder Windows would allow is enough")
def test_a_cmd_whose_folder_its_shell_would_read_is_not_run(tmp_path):
    program = tmp_path / "A&calc" / "claude.cmd"
    program.parent.mkdir()
    program.write_text("#!/bin/sh\necho '2.1.358 (Claude Code)'\n")
    program.chmod(0o755)
    assert cc._run(str(program), ["--version"], 5) is None
