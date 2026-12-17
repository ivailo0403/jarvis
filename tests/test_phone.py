"""The phone line without a real phone: Twilio, the tunnel and the speech models are swapped for fakes."""

from __future__ import annotations

import json

import pytest

from jarvis import contacts as C
from jarvis import phone
from jarvis.phone import twilio
from jarvis.tools import ToolContext, build_registry
from jarvis.tools import phone as PT
from jarvis.tools.registry import Risk


class FakeTwilio:
    def __init__(self, sid, token):
        self.sid = sid
        FakeTwilio.made.append(self)

    made: list = []
    calls: list = []
    urls: list = []
    fail = ""

    def account(self):
        if FakeTwilio.fail:
            raise twilio.TwilioError(FakeTwilio.fail)
        return {"type": "Trial", "friendly_name": "My first account"}

    def number_sid(self, n):
        return "PN1"

    kind = "twilio"

    def number_kind(self, n):
        return FakeTwilio.kind

    def call(self, to, from_, twiml, limit):
        if FakeTwilio.fail:
            raise twilio.TwilioError(FakeTwilio.fail)
        FakeTwilio.calls.append({"to": to, "from": from_, "twiml": twiml, "limit": limit})
        return {"sid": "CA1"}

    def set_voice_url(self, number, url):
        FakeTwilio.urls.append(url)


class FakeTunnel:
    url = "https://abc-def.trycloudflare.com"

    def up(self):
        return True

    def stop(self):
        pass


@pytest.fixture
def line(tmp_path, monkeypatch):
    FakeTwilio.calls, FakeTwilio.urls, FakeTwilio.fail, FakeTwilio.kind = [], [], "", "twilio"
    data = tmp_path / "data"
    data.mkdir()
    cfg = {"user": {"name": "Ivaylo"}}
    ln = phone.line_for(data, cfg)
    ln.client_factory = FakeTwilio
    monkeypatch.setattr(phone, "installed", lambda: "")
    monkeypatch.setattr(phone.Line, "_start_server", lambda self: None)

    def start(self):
        self.tunnel = FakeTunnel()
        return self.tunnel.url

    monkeypatch.setattr(phone.Line, "start", start)
    from jarvis.phone import bot

    monkeypatch.setattr(bot, "build_services", lambda line, call: {"brain": "fake"})
    ctx = ToolContext(workspace=tmp_path, allowed_roots=[tmp_path], data_dir=data, cfg=cfg)
    yield ln, ctx
    ln.pending.clear()
    ln.active.clear()


def connect(ln):
    return ln.connect("AC" + "a" * 32, "t" * 32, "+1 555 000 1111")


# ---- Twilio's signature ---------------------------------------------------------------------------
def test_signature_matches_twilios_documented_example():
    # Checked against twilio.request_validator.RequestValidator("12345").compute_signature(url, form).
    url = "https://example.com/myapp.php?foo=1&bar=2"
    form = {"CallSid": "CA1234567890ABCDE", "Caller": "+12349013030", "Digits": "1234", "From": "+12349013030",
            "To": "+18005551212"}
    assert twilio.signature("12345", url, form) == "vNe7KK2kJwCsxc9K3OLkkKB3qqI="
    assert twilio.valid("12345", url, form, "vNe7KK2kJwCsxc9K3OLkkKB3qqI=")
    assert not twilio.valid("12345", url, {**form, "Digits": "9"}, "vNe7KK2kJwCsxc9K3OLkkKB3qqI=")
    assert not twilio.valid("", url, form, "")


def test_twiml_escapes_what_it_carries():
    t = twilio.stream_twiml('wss://x/"s', 'a"<b')
    assert '"s' not in t.replace('&quot;s', '') and "&lt;b" in t


# ---- keys ---------------------------------------------------------------------------------------
def test_keys_are_checked_then_kept_private(line):
    ln, _ = line
    with pytest.raises(phone.PhoneError):
        ln.connect("nope", "t" * 32, "+15550001111")
    FakeTwilio.fail = "Authenticate"
    with pytest.raises(phone.PhoneError):
        connect(ln)
    assert not ln.configured()
    FakeTwilio.fail = ""
    assert connect(ln)["number"] == "+15550001111"
    assert ln.configured() and ln.keys()[2] == "+15550001111"
    st = ln.status()
    assert "t" * 32 not in json.dumps(st)  # the token never goes to the page
    ln.forget()
    assert not ln.configured()


def test_twilio_numbers_and_verified_mobiles_are_told_apart():
    import httpx

    def answer(req):
        if req.url.path.endswith("/IncomingPhoneNumbers.json"):
            return httpx.Response(200, json={"incoming_phone_numbers": [{"phone_number": "+15550001111", "sid": "PN1"}]})
        if req.url.path.endswith("/OutgoingCallerIds.json"):
            return httpx.Response(200, json={"outgoing_caller_ids": [{"phone_number": "+359885000000"}]})
        return httpx.Response(404, json={"message": "nope"})

    c = twilio.Client("AC1", "t", http=httpx.Client(transport=httpx.MockTransport(answer)))
    assert c.number_kind("+15550001111") == "twilio"
    assert c.number_kind("+359885000000") == "verified"
    with pytest.raises(twilio.TwilioError, match="verified caller ID"):
        c.number_kind("+4915888623971")  # the shared demo number of the Console's "Try out Voice"


def test_calling_from_his_own_verified_mobile(line):
    ln, _ = line
    FakeTwilio.kind = "verified"
    assert ln.connect("AC" + "a" * 32, "t" * 32, "+359 885 000 000")["kind"] == "verified"
    assert ln.status()["kind"] == "verified"
    ln.place("+359888123456", "Luna", "x")
    assert FakeTwilio.calls[-1]["from"] == "+359885000000"
    ln.pending.clear()
    with pytest.raises(phone.PhoneError, match="Answering needs a number you got in Twilio"):
        ln.set_answering(True)
    ln.set_answering(False)  # nothing to clear at Twilio
    assert FakeTwilio.urls == []


# ---- placing a call -------------------------------------------------------------------------------
def test_a_call_goes_out_with_a_one_time_token(line):
    ln, _ = line
    connect(ln)
    call = ln.place("+359888123456", "Luna", "Book a table")
    sent = FakeTwilio.calls[-1]
    assert sent["to"] == "+359888123456" and sent["from"] == "+15550001111"
    assert sent["limit"] == 10 * 60 + 60
    assert 'url="wss://abc-def.trycloudflare.com/twilio/stream"' in sent["twiml"]
    token = sent["twiml"].split('value="')[1].split('"')[0]
    assert call["status"] == "ringing" and "_prep" not in call
    with pytest.raises(phone.PhoneError):  # one call at a time
        ln.place("+359888999999", "x", "y")
    assert ln.claim("wrong") is None
    assert ln.claim(token)["who"] == "Luna"
    assert ln.claim(token) is None  # only once


def test_unanswered_calls_expire_and_are_reported(line, monkeypatch):
    ln, _ = line
    connect(ln)
    seen = []
    ln.listeners.append(seen.append)
    ln.place("+359888123456", "Luna", "Book a table")
    for c in ln.pending.values():
        c["_expires"] = 0
    assert not ln.busy()
    done = [e for e in seen if e["done"]][-1]
    assert done["text"] == "Call to Luna: nobody answered."
    assert ln.history()[0]["status"] == "no answer"


def test_bulgarian_needs_its_voice_first(line):
    ln, _ = line
    connect(ln)
    with pytest.raises(phone.PhoneError, match="Bulgarian"):
        ln.place("+359888123456", "Luna", "x", "bg")
    ln.set_azure("k" * 20, "westeurope")
    assert ln.place("+359888123456", "Luna", "x", "bg")["language"] == "bg"


def test_twilio_refusing_the_call_is_reported(line):
    ln, _ = line
    connect(ln)
    FakeTwilio.fail = "The number +359888123456 is unverified. Trial accounts may only make calls to verified numbers."
    with pytest.raises(phone.PhoneError, match="unverified"):
        ln.place("+359888123456", "Luna", "x")
    assert not ln.busy() and ln.history()[0]["status"] == "failed"


# ---- answering ----------------------------------------------------------------------------------
def test_answering_is_off_until_switched_on(line):
    ln, _ = line
    connect(ln)
    assert ln.incoming({"From": "+359888111222", "CallSid": "CA9"}) is None
    ln.set_answering(True)
    assert FakeTwilio.urls[-1] == "https://abc-def.trycloudflare.com/twilio/voice"
    C.book(ln.data_dir).add("Petar", phone="0888 111 222")
    token = ln.incoming({"From": "+359888111222", "CallSid": "CA9"})
    call = ln.claim(token)
    assert call["direction"] == "inbound" and call["who"].startswith("Petar")
    ln.active.clear()
    ln.set_answering(False)
    assert FakeTwilio.urls[-1] == ""
    assert ln.incoming({"From": "+359888111222"}) is None


# ---- the doors Twilio knocks on ---------------------------------------------------------------------
def test_webhook_needs_twilios_signature_and_the_stream_needs_its_token(line):
    pytest.importorskip("fastapi")
    pytest.importorskip("multipart")
    from fastapi.testclient import TestClient

    from jarvis.phone.web import make_app

    ln, _ = line
    connect(ln)
    ln.tunnel = FakeTunnel()
    ln.set_answering(True)
    client = TestClient(make_app(ln))
    form = {"From": "+359888111222", "To": "+15550001111", "CallSid": "CA9"}
    assert client.post("/twilio/voice", data=form).status_code == 403
    bad = twilio.signature("x" * 32, FakeTunnel.url + "/twilio/voice", form)
    assert client.post("/twilio/voice", data=form, headers={"X-Twilio-Signature": bad}).status_code == 403
    good = twilio.signature("t" * 32, FakeTunnel.url + "/twilio/voice", form)
    r = client.post("/twilio/voice", data=form, headers={"X-Twilio-Signature": good})
    assert r.status_code == 200 and "<Connect><Stream" in r.text
    with client.websocket_connect("/twilio/stream") as ws:  # a stream with a made-up token is closed at once
        ws.send_text(json.dumps({"event": "connected"}))
        ws.send_text(json.dumps({"event": "start", "start": {"streamSid": "MZ", "customParameters": {"token": "guess"}}}))
        with pytest.raises(Exception):
            ws.receive_text()
    assert client.get("/docs").status_code == 404 and client.get("/").status_code == 404


# ---- the tools ----------------------------------------------------------------------------------
def test_jarvis_calls_only_on_your_word(line):
    _, ctx = line
    reg = build_registry({"tools": {"enabled": []}})
    tool = reg.get("ai_call")
    assert tool is not None and reg.get("phone_line") and reg.get("call_log")
    C.book(ctx).add("Luna", phone="+359 32 123 456")
    ctx.request = "call Luna and book a table for two at 8"
    assert tool.risk_for({"to": "Luna", "purpose": "x"}, ctx) == Risk.SAFE
    assert tool.risk_for({"to": "+359888999000", "purpose": "x"}, ctx) == Risk.CONFIRM  # a number he didn't give
    ctx.request = "what's Luna's number?"  # no call asked for
    assert tool.risk_for({"to": "Luna", "purpose": "x"}, ctx) == Risk.CONFIRM
    ctx.request = "звънни на 0888 999 000 и питай дали поръчката е готова"
    assert tool.risk_for({"to": "0888999000", "purpose": "x"}, ctx) == Risk.SAFE
    ctx.request = "check the line"
    assert reg.get("phone_line").risk_for({"action": "answer_on"}, ctx) == Risk.CONFIRM
    ctx.request = "start answering my calls"
    assert reg.get("phone_line").risk_for({"action": "answer_on"}, ctx) == Risk.SAFE


def test_ai_call_tool_reports_plainly(line):
    ln, ctx = line
    assert PT.ai_call(ctx, "0888 123 456", "x").startswith("ERROR: The phone line isn't connected")
    connect(ln)
    assert PT.ai_call(ctx, "0888 123 456", "  ").startswith("ERROR: say what the call is for")
    assert PT.ai_call(ctx, "Nobody", "x").startswith("ERROR: I have no phone number for Nobody")
    out = PT.ai_call(ctx, "0888 123 456", "Ask if the paint arrived")
    assert out.startswith("Ringing 0888 123 456 (+359888123456) now") and FakeTwilio.calls[-1]["to"] == "+359888123456"
    assert "Number +15550001111" in PT.phone_line(ctx)
    assert PT.call_log(ctx) == "No calls yet."


def test_report_text():
    base = {"direction": "outbound", "who": "Luna", "answered": 1, "seconds": 95, "status": "done"}
    assert phone.report_text({**base, "report": "Booked for 8."}) == "Call to Luna (1.6 min): Booked for 8."
    assert phone.report_text({**base, "transcript": [{"who": "them", "text": "We're closed."}]}).endswith("They said: We're closed.")
    assert phone.report_text({"direction": "inbound", "who": "+359888", "status": "failed", "error": "boom"}) == "Call from +359888 failed: boom"


def test_the_call_brain_knows_its_limits():
    from jarvis.phone import bot

    call = {"direction": "outbound", "who": "Luna", "goal": "Book a table for 2", "language": "en"}
    p = bot.system_prompt(call, "Ivaylo", "JARVIS")
    assert "Book a table for 2" in p and "never pretend to be a human" in p and "Never agree to pay" in p
    assert bot.opening(call, "Ivaylo", "JARVIS") == "Hello, this is JARVIS, Ivaylo's AI assistant, calling on his behalf."
    assert "изкуствен интелект" in bot.opening({**call, "language": "bg"}, "Ивайло", "JARVIS")
    assert "Take a message" in bot.system_prompt({"direction": "inbound"}, "Ivaylo", "JARVIS")
    msgs = [{"role": "system", "content": "s"}, {"role": "assistant", "content": "Hi"},
            {"role": "user", "content": [{"type": "text", "text": "Hello?"}]}, {"role": "tool", "content": "{}"}]
    assert bot.transcript_of(msgs) == [{"who": "jarvis", "text": "Hi"}, {"who": "them", "text": "Hello?"}]
