"""AI on this computer or network: which addresses are used and which never,
against real sockets, and the programs' own ways of answering."""

import re
import json
import socket
import threading
import time

import httpx
import pytest

from app.edition import ai_local, store
from app.services import ai_service
from app.services.ai_service import AIProviderError
from tests.edition.page_server import picture
from tests.edition.ai_server import ENTRY, THINKING, LocalAI, far_away, good_model, ollamas, said, slowly

LAN = ("192.168.1.20", "10.1.2.3", "172.16.0.9", "172.31.255.1", "fd12:3456::7")


@pytest.fixture(autouse=True)
def desktop(monkeypatch, db_engine):
    monkeypatch.setenv("SLOWBOOKS_DESKTOP", "1")
    monkeypatch.delenv("SLOWBOOKS_SERVER_MODE", raising=False)
    monkeypatch.setenv("APP_PORT", "3001")
    monkeypatch.setattr(ai_local, "_own_ports", set())
    monkeypatch.setattr(ai_local, "_known", {})


@pytest.fixture
def ai():
    made = []

    def make(*a, **k):
        made.append(LocalAI(*a, **k))
        store.save_setting("ai_local_url", made[-1].url, "t")
        return made[-1]

    yield make
    for one in made:
        one.close()


def names(monkeypatch, table: dict):
    """The computer's look-up of names, from a table; a list of lists answers
    one look-up after the other."""
    asked, real = [], socket.getaddrinfo

    def getaddrinfo(host, port, *a, **k):
        if host[0].isdigit() or ":" in host:  # an address, on its way to the connection
            return real(host, port, *a, **k)
        asked.append(host)
        found = table.get(host)
        if found is None:
            raise socket.gaierror(-2, "Name or service not known")
        if found and isinstance(found[0], list):
            found = found.pop(0) if len(found) > 1 else found[0]
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in found]

    monkeypatch.setattr(ai_local.socket, "getaddrinfo", getaddrinfo)
    return asked


def used(url, scope="computer"):
    return ai_local.resolve(ai_local.parse(url, scope))


# -- the address rule ----------------------------------------------------------


@pytest.mark.parametrize("url, base", [
    ("http://localhost:11434", "http://localhost:11434/v1"),
    ("localhost:11434", "http://localhost:11434/v1"),
    (" HTTP://LocalHost:1234/v1/ ", "http://localhost:1234/v1"),
    ("http://127.0.0.1:8080/", "http://127.0.0.1:8080/v1"),
    ("http://[::1]:11434", "http://[::1]:11434/v1"),
    ("http://[0:0:0:0:0:0:0:1]:11434", "http://[::1]:11434/v1"),
    ("https://ai-pc.local", "https://ai-pc.local/v1"),
    ("http://ai-pc:80", "http://ai-pc/v1"),
])  # fmt: skip
def test_an_address_is_read(url, base):
    assert ai_local.parse(url, "computer").base == base


@pytest.mark.parametrize("url", [
    "", "http://", "ftp://localhost:1", "file:///etc/passwd", "javascript:alert(1)", "gopher://127.0.0.1",
    "http://user:password@localhost:11434", "http://localhost:11434@evil.example", "http://127.0.0.1\\@evil.example",
    "http://localhost:11434/admin", "http://localhost:11434/v1/chat/completions", "http://localhost:11434/v1/../admin",
    "http://localhost:11434?x=1", "http://localhost:11434#x", "http://localhost:99999", "http://localhost:0", "http://localhost:-1",
    "http://local host", "http://localhost\n:11434", "http://localhost\r\nHost: x", "http://loc\x00alhost", "http://ex%61mple.local",
    "http://2130706433:11434", "http://0x7f000001:11434", "http://0x7f.0.0.1", "http://0177.0.0.1", "http://127.1:11434",
    "http://127.0.0.1.:11434", "http://127.0.0.01", "http://127.0.0.256", "http://a..b", "http://-a", "http://localhost.",
    "http://[::1%lo]:1", "http://[fe80::1%25eth0]", "http://[::ffff:1]x", "http://[1:2]", "http://\u0661\u0662\u0667.0.0.1", "http://\uff11\uff12\uff17.0.0.1",
    "http://l\u043ecalhost:1", "http://127\u30020\u30020\u30021", "http://" + "a" * 400,
])  # fmt: skip
def test_what_is_not_a_plain_address_is_refused_with_a_sentence(url, monkeypatch):
    names(monkeypatch, {})
    with pytest.raises(ai_local.BadAddress) as no:
        ai_local.parse(url, "network")
    assert str(no.value).endswith(".") and "password" not in url or "password out of" in str(no.value)


NEVER = (
    "169.254.169.254", "169.254.1.1", "0.0.0.0", "255.255.255.255", "224.0.0.1", "8.8.8.8", "100.100.100.200", "100.64.0.1",
    "172.32.0.1", "192.0.0.192", "168.63.129.16", "198.18.0.1", "::", "fe80::1", "ff02::1", "2001:4860:4860::8888",
    "fd00:ec2::254", "fd20:ce::254", "::ffff:169.254.169.254", "::ffff:8.8.8.8", "64:ff9b::a9fe:a9fe", "2002:7f00:1::", "::7f00:1", "fec0::1",
)  # fmt: skip


@pytest.mark.parametrize("ip", NEVER)
@pytest.mark.parametrize("scope", ["computer", "network"])
def test_these_addresses_are_never_used_by_number_or_by_name(ip, scope, monkeypatch):
    names(monkeypatch, {"ai-pc.local": [ip]})
    for host in (f"[{ip}]" if ":" in ip else ip, "ai-pc.local"):
        with pytest.raises(ai_local.BadAddress):
            used(f"http://{host}:11434", scope)


def test_this_computer_is_this_computer_only(monkeypatch):
    names(monkeypatch, {"me": ["127.0.1.1"], "ai-pc.local": ["192.168.1.20"], "v6": ["::1", "127.0.0.1"]})
    assert used("http://localhost:11434") == ["127.0.0.1", "::1"]
    assert used("http://[::ffff:127.0.0.1]:11434") == ["127.0.0.1"], "IPv4 in IPv6's clothes is judged as what it is"
    assert used("http://me:11434") == ["127.0.1.1"]
    assert used("http://v6:11434") == ["127.0.0.1", "::1"]
    for ip in (*LAN, "ai-pc.local"):
        host = f"[{ip}]" if ":" in ip else ip
        with pytest.raises(ai_local.BadAddress, match="on my network"):
            used(f"http://{host}:11434")
        if ip in LAN:
            assert used(f"http://{host}:11434", "network") == [ip]


def test_localhost_is_not_asked_of_anyone(monkeypatch):
    asked = names(monkeypatch, {"localhost": ["8.8.8.8"]})
    assert used("http://localhost:1") == ["127.0.0.1", "::1"] and not asked


@pytest.mark.parametrize("found", [
    ["192.168.1.20", "8.8.8.8"], ["8.8.8.8", "192.168.1.20"], ["192.168.1.20", "169.254.169.254"], ["127.0.0.1", "2001:db8::1"], ["::ffff:1.1.1.1", "10.0.0.1"],
])  # fmt: skip
def test_one_bad_address_among_several_and_the_name_is_not_used(found, monkeypatch):
    names(monkeypatch, {"ai-pc.local": found})
    with pytest.raises(ai_local.BadAddress):
        used("http://ai-pc.local:11434", "network")


def test_a_names_link_local_address_beside_the_real_one_is_left_aside(monkeypatch):
    names(monkeypatch, {"ai-pc.local": ["fe80::1%eth0", "192.168.1.20"], "odd.local": ["fe80::1"]})
    assert used("http://ai-pc.local:11434", "network") == ["192.168.1.20"]
    with pytest.raises(ai_local.BadAddress):
        used("http://odd.local:11434", "network")


def test_a_name_that_is_not_there(monkeypatch):
    names(monkeypatch, {})
    with pytest.raises(ai_local.BadAddress, match="no computer named nowhere.local"):
        used("http://nowhere.local:11434", "network")


def test_this_apps_own_port(monkeypatch):
    mine = socket.gethostbyname(socket.gethostname())
    names(monkeypatch, {"me.local": ["127.0.0.1"]})
    for host in ("localhost", "127.0.0.1", "127.9.9.9", "[::1]", "me.local"):
        with pytest.raises(ai_local.BadAddress, match="PraxeumBooks itself"):
            used(f"http://{host}:3001")
        assert used(f"http://{host}:3002")
    if mine.startswith(("10.", "192.168.", "172.")):  # the same computer by its address on the network
        with pytest.raises(ai_local.BadAddress):
            used(f"http://{mine}:3001", "network")
    assert used("http://192.168.1.20:3001", "network"), "another computer's 3001 is not ours"

    class Request:
        scope = {"server": ("127.0.0.1", 5555)}

    ai_local.note_own_port(Request)
    with pytest.raises(ai_local.BadAddress):
        used("http://localhost:5555")


def test_on_a_server_it_is_off_until_it_is_turned_on(monkeypatch):
    for env in ({"SLOWBOOKS_SERVER_MODE": "1"}, {"SLOWBOOKS_DESKTOP": "0"}):
        with monkeypatch.context() as m:
            for k, v in env.items():
                m.setenv(k, v)
            for url, scope in (("http://localhost:11434", "computer"), ("http://192.168.1.20:11434", "network")):
                with pytest.raises(ai_local.BadAddress, match="server"):
                    used(url, scope)
            with pytest.raises(ai_local.BadAddress):
                ai_local.find()
            store.save_setting("ai_local_on_server", "1", "t")
            assert used("http://localhost:11434")
            assert ai_local.where(ai_local.parse("http://localhost:1", "computer")) == ("computer", "Stays on the server")
            store.save_setting("ai_local_on_server", "0", "t")


# -- the connection ------------------------------------------------------------


def ask(question="What is the total due?", **k):
    return ai_service.call_provider("local", "", "qwen3:14b", "s", question, **k)


def test_the_name_is_looked_up_once_and_that_address_is_connected_to(ai, monkeypatch):
    """A name that says 127.0.0.1 when it is checked and the metadata address
    when it is used: there is no second time."""
    server = ai()
    asked = names(monkeypatch, {"ai-pc.local": [["127.0.0.1"], ["169.254.169.254"]]})
    store.save_setting("ai_local_url", f"http://ai-pc.local:{server.port}", "t")
    connected = []
    real = socket.create_connection
    monkeypatch.setattr(socket, "create_connection", lambda at, *a, **k: connected.append(at) or real(at, *a, **k))
    assert "1,284.50" in ask()
    assert asked == ["ai-pc.local"] and connected == [("127.0.0.1", server.port)]
    assert server.seen[-1][2]["Host"] == f"ai-pc.local:{server.port}"
    with pytest.raises(AIProviderError):  # the next question looks again, and refuses what it finds
        ask()
    assert len(connected) == 1


def test_a_redirect_is_not_followed(ai):
    other = LocalAI()
    server = ai(lambda body: (307, b"", {"Location": other.url + "/v1/chat/completions"}))
    try:
        with pytest.raises(AIProviderError, match="not followed"):
            ask()
        assert len(server.seen) == 1 and not other.seen
    finally:
        other.close()


def test_no_proxy_and_no_key(ai, monkeypatch):
    server, proxy = ai(), LocalAI()
    try:
        for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            monkeypatch.setenv(name, proxy.url)
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        ask()
        assert not proxy.seen
        headers = {k.lower(): v for k, v in server.seen[-1][2].items()}
        assert "authorization" not in headers and ai_local.NO_KEY not in json.dumps(server.seen)
    finally:
        proxy.close()


def test_the_second_address_of_a_name_is_tried(ai):
    server = ai()
    here = ai_local.parse(server.url, "computer")
    got = ai_local._connect(here, ["127.0.0.9", "127.0.0.1"], "GET", here.base + "/models", None, None, 5)
    assert got.status_code == 200


# -- what the programs send ----------------------------------------------------


def test_a_thinking_models_thoughts_are_left_out(ai):
    server = ai(lambda body: said(THINKING + "The total due is $1,284.50."))
    assert ask() == "The total due is $1,284.50."
    server.answer = lambda body: said(THINKING.replace("<think>", "") + "Yes.")  # the opening tag is in the program's template
    assert ask() == "Yes."
    server.answer = lambda body: said("", reasoning="Let me see", usage=(5, 8192)) | {"choices": [{"message": {"content": "", "reasoning": "Let me see"}, "finish_reason": "length"}]}
    with pytest.raises(AIProviderError, match="used up its room thinking"):
        ask()
    server.answer = lambda body: said("<think> and on and on")
    with pytest.raises(AIProviderError, match="empty answer"):
        ask()


@pytest.mark.parametrize("answer, words", [
    (b"", "not an answer"), (b"<html>hello</html>", "not an answer"), (b'{"choices": [{"mess', "not an answer"), (b"null", "not an answer"),
    (b"[1, 2]", "not an answer"), (b'"text"', "not an answer"), (b"[" * 100_000, "not an answer"), (b"\xff\xfe\x00", "not an answer"),
    ({}, "empty answer"), ({"choices": []}, "empty answer"), ({"choices": None}, "empty answer"), ({"choices": [None]}, "empty answer"),
    ({"choices": {"0": 1}}, "empty answer"), ({"choices": [{"message": "hi"}]}, "empty answer"), ({"choices": [{"message": {"content": 7}}]}, "empty answer"),
    ({"choices": [{"message": {"content": [{"type": "image"}]}}]}, "empty answer"),
    ((404, {"error": {"message": 'model "qwen3:14b" not found, try pulling it first'}}), "does not have the model qwen3:14b.*try pulling"),
    ((500, {"error": {"message": "model requires more system memory (9 GiB) than is available (4 GiB)"}}), "problem of its own.*more system memory"),
    ((500, b"Traceback (most recent call last)"), "problem of its own"), ((400, {"error": "bad\x1b[31m\nthing"}), 'did not accept the question. It says: "bad .31m thing"'),
    ((401, {"error": {"message": "An LM Studio API token is required"}}), "wants a key. An administrator can enter it"), ((418, b"[]"), "did not accept"),
])  # fmt: skip
def test_whatever_it_sends_the_person_gets_a_sentence(answer, words, ai):
    ai(lambda body: answer)
    with pytest.raises(AIProviderError, match=words) as no:
        ask()
    assert "Traceback" not in str(no.value) and "local:" not in str(no.value)


def test_parts_of_an_answer_are_put_together(ai):
    ai(lambda body: {"choices": [{"message": {"content": [{"type": "text", "text": "The total "}, {"type": "text", "text": "is $5."}]}}]})
    assert ask() == "The total is $5."


def test_slow_too_slow_and_too_much(ai, monkeypatch):
    server = ai(slowly(1.2))
    assert ask(timeout=0.2), "upstream's time limit is for providers with big computers"
    monkeypatch.setattr(ai_local, "SECONDS", 0.5)
    with pytest.raises(AIProviderError, match="too long"):
        ask()
    monkeypatch.setattr(ai_local, "MAX_ANSWER", 5000)
    server.answer = lambda body: said("x" * 9000)
    with pytest.raises(AIProviderError, match="far more than an answer"):
        ask()


def test_a_page_has_longer(ai, monkeypatch):
    """Real models took 250 to 300 seconds for one on a computer without a
    graphics card, and with 300 most of their work was thrown away."""
    assert ai_local.PAGE_SECONDS >= 2 * 300
    ai(slowly(1.2))
    monkeypatch.setattr(ai_local, "SECONDS", 0.3)
    monkeypatch.setattr(ai_local, "PAGE_SECONDS", 30.0)
    page = {"model": "m", "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}}]}]}
    here = ai_local.address()
    at = f"{here.scheme}://{here.netloc}/v1/chat/completions"
    assert ai_local.send("POST", at, None, page).status_code == 200
    monkeypatch.setattr(ai_local, "PAGE_SECONDS", 0.3)
    with pytest.raises(httpx.TimeoutException):
        ai_local.send("POST", at, None, page)


def test_an_answer_that_trickles_in_ends_too(monkeypatch):
    """Each byte starts httpx's own clock again."""
    listener = socket.create_server(("127.0.0.1", 0))

    def trickle():
        try:
            conn, _ = listener.accept()
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n")
            while True:
                conn.sendall(b" ")
                time.sleep(0.05)
        except OSError:
            pass

    threading.Thread(target=trickle, daemon=True).start()
    store.save_setting("ai_local_url", f"http://127.0.0.1:{listener.getsockname()[1]}", "t")
    monkeypatch.setattr(ai_local, "SECONDS", 0.6)
    started = time.monotonic()
    with pytest.raises(AIProviderError, match="too long"):
        ask()
    listener.close()
    assert time.monotonic() - started < 15


def test_it_is_not_running(ai):
    ai().close()
    with pytest.raises(AIProviderError, match="Start it on its computer"):
        ask()


def test_a_tool_call_is_handed_back_as_json(ai):
    """Upstream writes the arguments as Python does. Ollama answers that with
    an error, so no second round would ever work."""
    server = ai(version=None)
    got = ai_service.call_with_tools("local", "", "qwen3:14b", "How much is in Checking?", ai_local._TOOL, lambda name, **k: {"balance": "7316.40"})
    assert got["success"] and "7,316.40" in got["final_response"] and got["tool_calls"][0]["params"] == {"account": "Checking"}
    handed = server.seen[-1][3]["messages"][1]["tool_calls"][0]["function"]["arguments"]
    assert json.loads(handed) == {"account": "Checking"}
    assert "tool_choice" not in server.seen[-1][3]


@pytest.mark.parametrize("arguments", ["{'a': 1", "[1]", "null", "", None, 7, [], '"x"'])
def test_a_tool_call_with_broken_arguments_stops_nothing(arguments, ai):
    ai(lambda body: said("Done.") if body["messages"][-1]["role"] == "tool" else said(None, tool=("account_balance", arguments)), version=None)
    got = ai_service.call_with_tools("local", "", "m", "q", ai_local._TOOL, lambda name, **k: {"given": k})
    assert got["final_response"] == "Done." and got["tool_calls"][0]["params"] == {}


# -- the cloud behind a local program ------------------------------------------


def test_a_model_that_is_sent_on_to_the_cloud_is_not_a_local_one(ai):
    """Ollama's own cloud models: "stays on this computer" would be untrue."""
    server = ai()
    for model in ("gpt-oss:120b-cloud", "kimi-k2:cloud", "X:CLOUD"):
        with pytest.raises(AIProviderError, match="does not run on your computer"):
            ai_service.call_provider("local", "", model, "s", "q")
    assert not server.seen
    assert [m["id"] for m in ai_service.list_models("local", "")] == ["qwen3:14b"], "nor offered, nor what does not write"


def test_a_program_with_no_model_says_so(ai):
    ai(models=())
    with pytest.raises(AIProviderError, match="no model yet"):
        ai_service.list_models("local", "")


# -- finding one ---------------------------------------------------------------


def test_find(ai, monkeypatch):
    ollama, studio = ai(), ai(models=("gemma-3-12b",), version=None)
    monkeypatch.setattr(ai_local, "KNOWN", {ollama.port: "Ollama", studio.port: "LM Studio", 1: "Jan"})
    assert ai_local.find() == [
        {"name": "Ollama", "url": f"http://localhost:{ollama.port}", "models": ["qwen3:14b"], "version": None},
        {"name": "LM Studio", "url": f"http://localhost:{studio.port}", "models": ["gemma-3-12b"], "version": None},
    ]
    monkeypatch.setenv("APP_PORT", str(ollama.port))
    assert [f["name"] for f in ai_local.find()] == ["LM Studio"], "this app does not find itself"


def test_find_reads_ollamas_version(ai, monkeypatch):
    server = ai()
    monkeypatch.setattr(ai_local, "KNOWN", {11434: "Ollama"})
    real = ai_local._connect

    def there(here, ips, method, url, *a, **k):
        return real(here, ips, method, url.replace("11434", str(server.port)), *a, **k)

    monkeypatch.setattr(ai_local, "_connect", there)
    assert ai_local.find()[0]["version"] == "0.12.3"


def test_find_does_not_wait_for_a_program_that_does_not_answer(monkeypatch):
    listener = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(ai_local, "KNOWN", {listener.getsockname()[1]: "Jan"})
    started = time.monotonic()
    assert ai_local.find() == [] and time.monotonic() - started < 3
    listener.close()


# -- trying one ----------------------------------------------------------------


def but(**wrong):
    """A good model, but for some answers."""

    def answer(body):
        asks = str(body["messages"][-1]["content"])
        for word, what in wrong.items():
            if word in asks and (word != "Look" or body.get("tools")):
                return what
        return good_model(body)

    return answer


@pytest.mark.parametrize("answer, insights, ask_box, words", [
    (good_model, True, True, "to prepare entries for your Inbox"),
    (lambda body: (lambda a: a["choices"][0]["message"].update(content=THINKING + (a["choices"][0]["message"]["content"] or "")) or a)(good_model(body)), True, True, "for questions"),
    (but(Look=said("It is $7,316.40, I think.")), True, False, "did not look up"),
    (but(Look=(400, {"error": {"message": "qwen does not support tools"}})), True, False, "did not look up"),
    (but(add=said("$475.50")), True, False, "added three amounts wrong"),
    (but(total=said("$1,210.00")), False, False, "read an amount wrong"),
    (but(April=said("Sales in April were $5,460.00.")), False, False, "made up a figure"),
])  # fmt: skip
def test_the_trial_says_what_a_model_is_good_for(answer, insights, ask_box, words, ai):
    server = ai(answer)
    store.save_setting("ai_local_url", None, "t")  # it is tried before it is chosen
    got = ai_local.test(server.url, "qwen3:14b")
    assert (got["insights"], got["ask"]) == (insights, ask_box) and words in got["sentence"]
    assert got["seconds"] < 5 and re.search(r"took (less than a|about a|about \d) second", got["sentence"])
    assert ai_local.address() is None, "trying is not choosing"


def _with_eyes(right=True):
    """A good model that sees: it answers what the drawn receipt says, which
    here only the test knows."""
    drawn, real = [], ai_local._drawn_receipt

    def draw():
        drawn.append(real())
        return drawn[-1]

    def answer(body):
        asks = body["messages"][-1]["content"]
        if isinstance(asks, list):
            data = next(p["image_url"]["url"] for p in asks if p["type"] == "image_url")
            assert data == drawn[-1][0] and picture(data.split(",", 1)[1])[0] > 800
            return said(f"The total is ${drawn[-1][1] if right else '12.00'}.")
        return good_model(body)

    return draw, answer


@pytest.mark.parametrize("own, right, pages, asked", [
    ({}, True, True, 1),
    ({}, False, False, 1),
    ({"/api/show": {"capabilities": ["completion", "tools"]}}, True, False, 0),  # it says itself that it is blind
])  # fmt: skip
def test_the_trial_says_whether_a_model_reads_papers(own, right, pages, asked, ai, monkeypatch):
    draw, answer = _with_eyes(right)
    monkeypatch.setattr(ai_local, "_drawn_receipt", draw)
    server = ai(answer, version=None, own=own)
    got = ai_local.test(server.url, "vl:8b")
    assert got["pages"] is pages and got["insights"] and got["ask"], "the rest is judged as before"
    assert ("It read a receipt from a picture" in got["sentence"]) == pages and ("cannot read photos" in got["sentence"]) != pages
    assert sum(isinstance(b["messages"][-1]["content"], list) for m, _, _, b in server.seen if b and "messages" in b) == asked
    assert ai_local.sees("vl:8b") is pages, "what it showed is remembered"


def test_a_program_that_takes_no_picture_fails_no_trial(ai):
    def answer(body):
        if isinstance(body["messages"][-1]["content"], list):
            return 500, {"error": {"message": "image input is not supported"}}
        return good_model(body)

    got = ai_local.test(ai(answer, version=None).url, "m")
    assert got["ask"] and got["pages"] is False


def test_the_drawn_receipt_is_new_each_time():
    totals = {ai_local._drawn_receipt()[1] for _ in range(20)}
    assert len(totals) > 15
    assert all(len(dots) == 35 for dots in ai_local._DOTS.values())


@pytest.mark.parametrize("own, version, sees", [
    ({"/api/show": {"capabilities": ["completion", "vision"]}}, "0.12.3", True),
    ({"/api/show": {"capabilities": ["completion"]}}, "0.12.3", False),
    ({"/api/show": (404, {"error": "model not found"})}, "0.12.3", None),
    ({"/api/show": b"<html>"}, "0.12.3", None),
    ({"/api/v1/models": {"models": [{"key": "other", "capabilities": {"vision": False}}, {"key": "vl", "capabilities": {"vision": True}}]}}, None, True),
    ({"/api/v1/models": {"models": [{"key": "x", "loaded_instances": [{"id": "vl"}], "capabilities": {"vision": False}}]}}, None, False),
    ({"/api/v1/models": {"models": [None, 3, {"key": "vl", "capabilities": "yes"}, {"key": "vl"}]}}, None, None),
    ({"/api/v1/models": []}, None, None),
])  # fmt: skip
def test_whether_a_model_sees_is_asked_of_the_program(own, version, sees, ai):
    server = ai(own=own, version=version)
    assert ai_local.sees("vl") is sees
    before = len(server.seen)
    assert ai_local.sees("vl") is sees and len(server.seen) == before, "and not at every page"


def test_whether_a_model_sees_when_nothing_is_there(ai):
    store.save_setting("ai_local_url", None, "t")
    assert ai_local.sees("vl") is None
    store.save_setting("ai_local_url", "http://localhost:1", "t")
    assert ai_local.sees("vl") is None


@pytest.mark.parametrize("answer", [b"no", b"[]", {"message": 3}, {"message": {"content": 5}}, {}, (500, {"error": "llama runner stopped"})])
def test_whatever_ollamas_own_address_sends_the_person_gets_a_sentence(answer, ai):
    ai(own={"/api/chat": answer})
    with pytest.raises(AIProviderError) as e:
        ai_local._reads_a_picture("vl")
    assert str(e.value).endswith((".", '"'))


def test_words_alone_go_to_ollama_as_before(ai):
    server = ai(own={"/api/chat": (500, {})})
    ask()
    assert [p for m, p, _, _ in server.seen if m == "POST"] == ["/v1/chat/completions"]


def test_a_trial_ends(ai, monkeypatch):
    server = ai(slowly(3))
    monkeypatch.setattr(ai_local, "TRIAL_SECONDS", 1.0)
    with pytest.raises(AIProviderError, match="too long"):
        ai_local.test(server.url, "m")


def test_a_trial_that_ends_at_the_look_up_says_slow(ai, monkeypatch):
    def answer(body):
        if body.get("tools"):
            time.sleep(1.5)
        return good_model(body)

    server = ai(answer)
    monkeypatch.setattr(ai_local, "TRIAL_SECONDS", 1.2)
    got = ai_local.test(server.url, "m")
    assert got["insights"] and not got["ask"] and "too slow on this computer" in got["sentence"]


def test_nothing_of_a_local_question_leaves(ai, monkeypatch):
    far = far_away(monkeypatch)
    ai()
    ask()
    ai_local.test(ai_local.address().base, "m")
    assert not far.seen


# -- a talk with tools ---------------------------------------------------------


def _changed(**line):
    return json.dumps(ENTRY | {"lines": [ENTRY["lines"][0] | line, ENTRY["lines"][1]]})


@pytest.mark.parametrize("entry", [
    None,  # it only talks
    ("propose_invoice", _changed(quantity=2)), ("propose_invoice", _changed(rate=41.5)), ("propose_invoice", _changed(rate=None)),
    ("propose_invoice", json.dumps(ENTRY | {"customer": "Consulting"})), ("propose_invoice", json.dumps(ENTRY | {"lines": ENTRY["lines"][:1]})),
    ("propose_invoice", json.dumps(ENTRY | {"lines": "two"})), ("propose_expense", json.dumps({"payee": "Harbor Paper", "amount": 285})), ("made_up", "{}"),
])  # fmt: skip
@pytest.mark.parametrize("version", ["0.12.3", None])
def test_who_gets_the_test_entry_wrong_prepares_nothing(entry, version, ai):
    def answer(body):
        if any(t["function"]["name"] == "propose_invoice" for t in body.get("tools") or []) and body["messages"][-1]["role"] == "user":
            return said("Done, the invoice is posted.") if entry is None else said(None, tool=entry)
        return good_model(body)

    got = ai_local.test(ai(answer, version=version).url, "m")
    assert got["ask"] and got["prepare"] is False and "got a test invoice wrong" in got["sentence"], got


def test_the_test_entry_is_the_boxs_own_and_reaches_no_books(client, ai):
    from app.edition import ask

    server = ai()
    assert ai_local.test(server.url, "m")["prepare"] is True
    first, then = [b for _, p, _, b in server.seen if p == "/api/chat" and any(t["function"]["name"] == "propose_invoice" for t in b.get("tools") or [])]
    assert {t["function"]["name"] for t in first["tools"]} == set(ask.tools_for(True, True)), "the real tools"
    assert ask.PREPARE in first["messages"][0]["content"] and first["messages"][1]["content"] == ask.TRIAL, "and the real instructions"
    assert [m["role"] for m in then["messages"]] == ["system", "user", "assistant", "tool"]
    assert then["messages"][2]["tool_calls"][0]["function"] == {"name": "propose_invoice", "arguments": ENTRY}
    assert then["messages"][3]["tool_name"] == "propose_invoice" and "TRY234" in then["messages"][3]["content"]
    with store.read() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM edition_proposals").scalar() == 0
    assert client.get("/api/invoices").json() == []


@pytest.mark.parametrize("words", [
    "The number of tokens to keep from the initial prompt is greater than the context length (n_keep: 5120>= n_ctx: 4096). Try to load the model with a larger context length.",
    "the request exceeds the available context size, try increasing it", "This model's maximum context length is 4096 tokens.",
])  # fmt: skip
def test_a_program_that_gives_it_too_little_room(words, ai):
    """LM Studio starts a model with 4,096 tokens, whatever the model can hold."""

    def answer(body):
        return (400, {"error": {"message": words}}) if len(body.get("tools") or []) > 5 else good_model(body)

    got = ai_local.test(ai(answer, version=None).url, "m")
    assert got["ask"] and got["prepare"] is False and "set its context length to 16,384 or more in your AI program" in got["sentence"]


def test_a_slow_test_entry_is_called_slow(ai, monkeypatch):
    def answer(body):
        if any(t["function"]["name"] == "propose_invoice" for t in body.get("tools") or []):
            time.sleep(1.5)
        return good_model(body)

    monkeypatch.setattr(ai_local, "PREPARING_SECONDS", 1.0)
    got = ai_local.test(ai(answer).url, "m")
    assert got["ask"] and not got["prepare"] and "too slow on this computer to prepare" in got["sentence"]


TOOL = {"type": "function", "function": {"name": "look", "description": "Looks.", "parameters": {"type": "object", "properties": {"at": {"type": "string"}}}}}


def _talk(rounds=1, letter="a", size=2000):
    call = {"id": "c1", "type": "function", "function": {"name": "look", "arguments": '{"at": "x"}'}}
    talk = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]
    for _ in range(rounds):
        talk += [{"role": "assistant", "content": None, "tool_calls": [call]}, {"role": "tool", "tool_call_id": "c1", "content": letter * size}]
    return {"model": "m", "messages": talk, "max_tokens": 8192, "temperature": 0.2, "tools": [TOOL]}


def test_a_talk_with_tools_goes_to_ollamas_own_address(ai):
    server = ai()
    ai_service.call_with_tools("local", "", "m", "Look it up.", {"account_balance": ai_local._TOOL["account_balance"]}, lambda _n, **_a: {"balance": "7316.40"})
    asked = [b for _, p, _, b in server.seen if p == "/api/chat"]
    assert len(asked) == 2 and not [p for _, p, _, _ in server.seen if p == "/v1/chat/completions"]
    assert all(b["options"]["num_ctx"] == 16384 and b["truncate"] is False for b in asked)
    server.seen.clear()
    last = _talk()
    del last["tools"]  # a last round that offers none is a part of the same talk
    ai_local.send("POST", f"{server.url}/v1/chat/completions", None, last)
    assert [p for _, p, _, _ in server.seen] == ["/api/chat"]


def test_a_talk_keeps_its_size_and_a_long_one_gets_more(ai):
    """Another num_ctx makes Ollama load the whole model again."""
    from app.edition import ask

    full = _talk(8, size=(ask.ROOM + ask.ROOM_FOR_TOOLS) // 8)
    sizes = [ai_local.to_ollama(body)["options"] for body in (_talk(), full)]
    assert [s["num_ctx"] for s in sizes] == [16384, 16384] and all(1024 <= s["num_predict"] <= 8192 for s in sizes)
    foreign = ai_local.to_ollama(_talk(8, "\u8cbb", ask.ROOM // 8))["options"]  # each of these letters is a token
    assert foreign["num_ctx"] == 32768, "an error in the middle of the talk otherwise"


@pytest.mark.parametrize("calls", ["x", {}, [None], [{"function": 3}], [{"function": {"name": 5}}], [{"function": {"name": "look", "arguments": "no object"}}], [{"function": {"name": "look"}}]])
def test_odd_calls_at_ollamas_own_address(calls, ai):
    odd = {"message": {"role": "assistant", "content": "hm", "tool_calls": calls}, "done_reason": "stop"}
    server = ai(own={"/api/chat": lambda body: odd if body["messages"][-1]["role"] == "user" else ollamas()(body)})
    got = ai_service.call_with_tools("local", "", "m", "q", {"look": TOOL["function"]}, lambda _n, **_a: {"n": 1}, max_calls=2)
    assert got["final_response"] and server.seen
