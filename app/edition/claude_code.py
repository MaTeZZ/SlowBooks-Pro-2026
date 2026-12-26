"""Is Claude Code on this computer, new enough, signed in and connected?

The app only looks. It runs two of Claude Code's own commands, `--version`
and `auth status`, and nothing else: installing, signing in and connecting
are lines the person copies into a terminal. It never opens a file of
Claude's and never passes on what a command printed.

    python -m app.edition.claude_code

says what is found on this computer (for a build workflow; exit code 1 when
Claude Code is not found).
"""

import json
import ntpath
import os
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# Before this version `auth status` could end in the middle of renewing the
# sign-in, and the person was then signed out (Claude Code's changelog,
# 2.1.301 and 2.1.317). Before 2.1.41 there is no such command, and its words
# would start a conversation. So an older one is never asked.
OLDEST = (2, 1, 317)
USED_LATELY = 7  # days
SETUP_PAGE = "https://code.claude.com/docs/en/setup"
INSTALL = {
    "windows": "irm https://claude.ai/install.ps1 | iex",
    "other": "curl -fsSL https://claude.ai/install.sh | bash",
}
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)\S* \(Claude Code\)", re.M)
# With one of these set, Claude Code uses it and not the person's plan. Not
# "every CLAUDE_CODE_USE_": CLAUDE_CODE_USE_POWERSHELL_TOOL has nothing to do
# with who pays.
_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
_CLOUDS = tuple(
    "CLAUDE_CODE_USE_" + c for c in ("BEDROCK", "VERTEX", "FOUNDRY", "MANTLE", "ANTHROPIC_AWS", "ANTHROPIC_GOOGLE_CLOUD")
)


# -- where it is ---------------------------------------------------------------
# Nothing here touches the computer: `there(path)` says which files exist, so
# the tests look at Windows from anywhere.


def _join(platform: str, *parts: str) -> str:
    return (ntpath if platform == "windows" else posixpath).join(*parts)


def _home(platform: str, env: dict) -> str:
    return env.get("USERPROFILE" if platform == "windows" else "HOME") or ""


def _the_apps_own(platform: str, path: str) -> bool:
    """The Claude app's program, which is called claude too: asking it for its
    version would open its window."""
    folders = path.lower().replace("\\", "/").split("/")
    return platform == "windows" and ("windowsapps" in folders or "anthropicclaude" in folders)


def native(platform: str, env: dict) -> str:
    """Where Anthropic's own installer puts it."""
    home = _home(platform, env)
    return _join(platform, home, ".local", "bin", "claude.exe" if platform == "windows" else "claude") if home else ""


def _on_path(platform: str, env: dict, there) -> list[str]:
    """Every `claude` a terminal would find, the one it takes first."""
    windows = platform == "windows"
    names = ("claude.exe", "claude.cmd") if windows else ("claude",)
    found = []
    for folder in (env.get("PATH") or "").split(";" if windows else ":"):
        folder = folder.strip().strip('"')
        # a relative entry would mean the folder the app happens to run in
        if (ntpath.splitdrive(folder)[0] and ntpath.isabs(folder)) if windows else folder.startswith("/"):
            found += [p for p in (_join(platform, folder, n) for n in names) if there(p)]
    return found


def _elsewhere(platform: str, env: dict) -> list[str]:
    """Where the other ways to install put it. An app opened from the dock or
    the Start menu does not always have a terminal's PATH."""
    home = _home(platform, env)
    if platform == "windows":
        local, roaming = env.get("LOCALAPPDATA"), env.get("APPDATA")
        return [
            *([_join(platform, local, "Microsoft", "WinGet", "Links", "claude.exe")] if local else []),
            *([_join(platform, roaming, "npm", "claude.cmd")] if roaming else []),
        ]
    brew = ["/opt/homebrew/bin/claude"] if platform == "macos" else ["/home/linuxbrew/.linuxbrew/bin/claude", "/usr/bin/claude"]
    old = [_join(platform, home, ".claude", "local", "claude")] if home else []
    return [*brew, "/usr/local/bin/claude", *old]


def places(platform: str, env: dict, there) -> list[str]:
    """Where Claude Code may be on this computer, the best first."""
    first = native(platform, env)
    known = [first] if first else []
    known += _on_path(platform, env, there) + _elsewhere(platform, env)
    return [p for p in dict.fromkeys(known) if there(p) and not _the_apps_own(platform, p)]


def call(platform: str, env: dict, there, path: str) -> str:
    """How the person starts it in a terminal. The installer does not put its
    folder on the PATH, and on Windows an older Claude app may answer to
    `claude`; so where `claude` would not reach it, by its address."""
    first = next(iter(_on_path(platform, env, there)), None)
    windows = platform == "windows"
    if path == native(platform, env) and path != first:
        return '& "$env:USERPROFILE\\.local\\bin\\claude.exe"' if windows else "~/.local/bin/claude"
    if first in (None, path):  # none: the app was opened without a terminal's PATH
        return "claude"
    return "& '" + path.replace("'", "''") + "'" if windows else shlex.quote(path)


def claude_app(platform: str, env: dict, there) -> bool:
    """The Claude app (the window, not the terminal's Claude Code) is here."""
    home, local = _home(platform, env), env.get("LOCALAPPDATA")
    if platform == "windows":
        known = [
            _join(platform, local, "Packages", "Claude_pzs8sxrjxfjjc"),
            _join(platform, local, "Microsoft", "WindowsApps", "claude.exe"),
            _join(platform, local, "AnthropicClaude", "claude.exe"),
        ] if local else []
    elif platform == "macos":
        known = ["/Applications/Claude.app", *([home + "/Applications/Claude.app"] if home else [])]
    else:
        known = ["/usr/bin/claude-desktop"]
    return any(there(p) for p in known)


# -- asking it -----------------------------------------------------------------


def _env() -> dict:
    """The person's own environment, as a terminal has it, without what is
    PraxeumBooks' (the books' address and keys) and what its bundle needs."""
    ours = ("SLOWBOOKS_", "PRAXEUMBOOKS_", "DATABASE_URL", "PAYROLL_", "APP_", "DYLD_", "LD_LIBRARY")
    secret = ("SECRET", "TOKEN", "PASSWORD", "KEY")
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper().startswith(("ANTHROPIC_", "CLAUDE_"))
        or not (k.upper().startswith(ours) or any(w in k.upper() for w in secret))
    }
    # a look is not a reason to report or to update
    return {**env, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1"}


_unfinished: subprocess.Popen | None = None


def _run(path: str, args: list[str], seconds: float, stop: bool = True) -> str | None:
    """What it printed; None when it did not start or did not finish in time.
    No shell and no window; the output goes to a file, because a pipe would be
    waited for as long as any child of the program holds it."""
    global _unfinished
    if not stop and _unfinished is not None and _unfinished.poll() is None:
        return None
    if path.lower().endswith(".cmd") and re.search(r"[&|<>^%!\"]", path):
        return None  # Windows runs a .cmd through its shell, which reads these
    try:
        with tempfile.TemporaryFile() as out:
            running = subprocess.Popen(
                [path, *args],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.DEVNULL,
                cwd=str(Path.home()),  # not a folder with settings of its own
                env=_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                running.wait(seconds)
            except subprocess.TimeoutExpired:
                if stop:
                    running.kill()
                    running.wait(5)
                else:
                    _unfinished = running
                return None
            out.seek(0)
            return out.read(65536).decode("utf-8", "replace")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return None


def _version(path: str) -> tuple | None | bool:
    """Its version; False when this is some other program; None: no answer."""
    said = _run(path, ["--version"], 10)
    if not said:
        return None
    found = _VERSION.search(said)
    return tuple(int(n) for n in found.groups()) if found else False


def _signed_in(path: str) -> dict:
    """{"in": True, False or None (it did not say), "how": its own word for
    the kind of sign-in}. The exit code says no more than the answer does.
    Not stopped when it is slow: it may be renewing the sign-in."""
    said = _run(path, ["auth", "status"], 20, stop=False) or ""
    try:
        answer = json.loads(said)
        signed, how = answer.get("loggedIn"), answer.get("authMethod")
    except (ValueError, AttributeError, RecursionError):
        signed = how = None
    if signed is True and _over(answer.get("loginExpiresAt")):
        signed = False
    return {"in": signed if isinstance(signed, bool) else None, "how": how if isinstance(how, str) else ""}


def _over(when) -> bool:
    try:
        return datetime.fromisoformat(when) < datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return False


def _platform() -> str:
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")


def look() -> dict:
    """What is on this computer."""
    platform, env = _platform(), dict(os.environ)

    def program(path):
        return os.path.isfile(path) and os.access(path, os.X_OK)

    seen = {"platform": platform, "state": "missing", "call": "claude", "version": None, "signed_in": {"in": None, "how": ""}}
    seen["app"] = claude_app(platform, env, os.path.lexists)
    for path in places(platform, env, program):
        version = _version(path)
        if version is False:
            continue
        seen.update(state="silent" if version is None else "here", call=call(platform, env, os.path.lexists, path), version=version)
        if version is not None:
            if version >= OLDEST:
                seen["signed_in"] = _signed_in(path)
            break
    first = next(iter(_on_path(platform, env, os.path.lexists)), "")
    seen["app_answers"] = _the_apps_own(platform, first)
    seen["keys"] = [k for k in _KEYS if env.get(k)]
    seen["clouds"] = [k for k in _CLOUDS if (env.get(k) or "0").lower() not in ("0", "false", "no", "off")]
    return seen


# -- saying it -----------------------------------------------------------------


def _line(key, ok, text, label=None, command=None, link=None) -> dict:
    line = {"key": key, "ok": ok, "text": text}
    if label:
        line["do"] = {"label": label, "command": command, **({"link": link} if link else {})}
    return line


def lines(seen: dict) -> list[dict]:
    """The first three of the four, from what look() saw."""
    claude, version = seen["call"], seen["version"]
    terminal = {"windows": "PowerShell", "macos": "Terminal"}.get(seen["platform"], "a terminal")
    paste = f"Copy this line into {terminal} and press Enter."
    if seen["state"] == "missing":
        install = INSTALL.get(seen["platform"], INSTALL["other"])
        text = (
            "The Claude app is on this computer, but Claude Code is not, and only Claude Code can be connected to your "
            f"books. {paste} Your Claude app stays as it is, and its Code tab can use the connection too."
            if seen["app"]
            else f"Claude Code was not found on this computer. {paste} It comes from Anthropic and needs a paid Claude plan."
        )
        return [
            _line("installed", False, text, "Copy the install line", install, SETUP_PAGE),
            _line("current", None, "Install Claude Code first."),
            _line("signed_in", None, "Install Claude Code first."),
        ]
    if seen["state"] == "silent":
        return [
            _line("installed", None, f"Claude Code is on this computer but did not answer. {paste} It says what is wrong.",
                  "Copy the check line", f"{claude} doctor", SETUP_PAGE),
            _line("current", None, "Not known until Claude Code answers."),
            _line("signed_in", None, "Not known until Claude Code answers."),
        ]  # fmt: skip
    shown = ".".join(map(str, version))
    out = [_line("installed", True, "Claude Code is installed.")]
    if version < OLDEST:
        return out + [
            _line("current", False, f"Version {shown} is too old for PraxeumBooks. {paste}", "Copy the update line", f"{claude} update"),
            _line("signed_in", None, "Update Claude Code first."),
        ]
    out.append(_line("current", True, f"Version {shown} is new enough."))
    signed = seen["signed_in"]["in"]
    if signed:
        # its own word: it has been seen to say so with a sign-in that no longer works
        out.append(_line("signed_in", True, "Claude Code says you are signed in."))
    elif signed is False:
        out.append(_line("signed_in", False, f"You are not signed in to Claude Code. {paste} Your browser opens, and you sign in there with your Claude account.",
                         "Copy the sign-in line", f"{claude} auth login"))  # fmt: skip
    else:
        out.append(_line("signed_in", None, f"Claude Code did not say whether you are signed in. {paste} If it does not ask you to sign in, type /login there.",
                         "Copy the start line", claude))  # fmt: skip
    return out


def connected(tokens: list[dict], claude: str = "claude", now: datetime | None = None, closed: str | None = None) -> dict:
    """The fourth: from this company's own AI connections, [{used, gone}].

    A connection's last use is the proof: Claude Code calls PraxeumBooks each
    time it starts and for `claude mcp list`, which needs no sign-in, asks the
    AI nothing and costs nothing. What Claude Code has in its own settings
    would show neither whose books they are nor whether the token still works.
    `closed`: why every AI is refused for now. A refused call is a use too, so
    the last use proves nothing then.
    """
    now = now or datetime.now(timezone.utc)
    working = [t for t in tokens if not t["gone"]]
    if not working:
        text = "The connection stopped working: the person who made it is no longer an administrator here." if tokens else "Claude Code is not connected to these books yet."
        return _line("connected", False, f"{text} Press Connect.")
    if closed:
        return _line("connected", None, closed)
    try_it = ("Copy the test line", f"{claude} mcp list")
    used = max((t["used"] for t in working if t["used"]), default=None)
    if used is None:
        return _line("connected", False, "The connection is made but was never used. Once you have run the Connect line, run this one to test it.", *try_it)
    if used.tzinfo is None:  # SQLite gives back no zone; it was stored as UTC
        used = used.replace(tzinfo=timezone.utc)
    if (now - used).days >= USED_LATELY:
        day = used.astimezone()
        return _line("connected", None, f"The connection was last used on {day:%B} {day.day}. Run this line to test it.", *try_it)
    ago = (now.astimezone().date() - used.astimezone().date()).days
    when = "today" if ago <= 0 else "yesterday" if ago == 1 else f"{ago} days ago"
    return _line("connected", True, f"Connected to these books. Last used {when}.")


def warnings(seen: dict) -> list[str]:
    out = []
    how = seen["signed_in"]["how"]
    if seen["clouds"]:
        out.append(f"Claude Code will bill your cloud account, not your plan: {seen['clouds'][0]} is set on this computer.")
    elif seen["keys"]:
        out.append(f"Claude Code will bill your API key, not your plan: {seen['keys'][0]} is set on this computer.")
    elif how in ("api_key", "api_key_helper"):
        out.append("Claude Code will bill your API key, not your plan: it is signed in with a key.")
    elif how == "third_party":
        out.append("Claude Code will bill your cloud account, not your plan: it is set up that way.")
    if seen["app_answers"] and seen["state"] != "missing":
        out.append(
            "When you type claude on this computer, the Claude app opens instead of Claude Code. Updating the Claude app puts that right. "
            "The lines copied from here work either way."
        )
    return out


def _tokens() -> list[dict]:
    """This company's AI connections: when each was last used, and whether it
    ended with the administrator who made it."""
    from app import database
    from app.edition import masking
    from app.models.api_tokens import ApiToken
    from app.services.api_token_service import maker_gone

    db = database.SessionLocal()
    try:
        rows = db.query(ApiToken).filter(ApiToken.is_active.is_(True)).all()
        return [{"used": t.last_used_at, "gone": maker_gone(db, t)} for t in rows if masking.is_ai({"label": t.label})]
    finally:
        db.close()


def _closed() -> str | None:
    from app.edition import ai_use

    return {
        ai_use.OFF: "Connected, but AI is turned off here.",
        ai_use.NO_CONSENT: "Connected, but it waits for the client's yes.",
    }.get(ai_use.shut())


def status(here: bool = True) -> dict:
    """`here`: this page is open on the computer the app runs on. Anywhere
    else what is installed here is not the person's, so it is not looked at."""
    if not here:
        first = _line("installed", None, "PraxeumBooks can only look for Claude Code from its own window, on the computer it runs on. "
                      "Install Claude Code on the computer where you will use it.", "How to install it", None, SETUP_PAGE)  # fmt: skip
        return {"here": False, "call": "claude", "lines": [first, connected(_tokens(), closed=_closed())], "warn": []}
    seen = look()
    return {"here": True, "call": seen["call"], "lines": [*lines(seen), connected(_tokens(), seen["call"], closed=_closed())], "warn": warnings(seen)}


if __name__ == "__main__":
    found = look()
    print(json.dumps(found))
    sys.exit(found["state"] != "here")
