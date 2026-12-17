"""Email and contacts, against a pretend mail server (no network)."""

from __future__ import annotations

import email
import email.policy
import imaplib
import os
import re
from email.message import EmailMessage
from pathlib import Path

import pytest

from jarvis import contacts as C
from jarvis.tools import Guard, ToolContext, build_registry
from jarvis.tools import mail as M
from jarvis.tools.registry import Risk


# ---- a pretend IMAP + SMTP server ------------------------------------------------------------------
class World:
    def __init__(self):
        self.password = "app-pass-1234"
        self.folders = {"INBOX": [], "[Gmail]/Sent Mail": [], "[Gmail]/Drafts": [], "[Gmail]/Trash": [],
                        "[Gmail]/All Mail": [], "Спам": [], "Sent": []}
        self.flags = {"[Gmail]/Sent Mail": "\\Sent", "[Gmail]/Drafts": "\\Drafts", "[Gmail]/Trash": "\\Trash",
                      "[Gmail]/All Mail": "\\All", "Спам": "\\Junk"}
        self.next_uid = 100
        self.sent: list[EmailMessage] = []
        self.searches: list[tuple] = []
        self.logins = 0

    def add(self, folder: str, raw: bytes, flags: set[str] | None = None) -> str:
        self.next_uid += 1
        self.folders[folder].append({"uid": str(self.next_uid), "raw": raw, "flags": set(flags or ())})
        return str(self.next_uid)


W: World


def unq(name: str) -> str:
    name = name.strip()
    if name.startswith('"'):
        name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return M.utf7_decode(name)


class FakeIMAP:
    capabilities = ("IMAP4REV1", "MOVE", "UIDPLUS")

    def __init__(self, host, port=993, ssl_context=None, timeout=None):
        self.host = host
        self.literal = None
        self.sel = None

    def login(self, user, pw):
        if pw != W.password:
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
        W.logins += 1
        return "OK", [b"ok"]

    def logout(self):
        return "BYE", [b""]

    def list(self):
        out = [b'(\\Noselect \\HasChildren) "/" "[Gmail]"']
        for name in W.folders:
            fl = " ".join(x for x in ("\\HasNoChildren", W.flags.get(name, "")) if x)
            out.append(f'({fl}) "/" "{M.utf7_encode(name)}"'.encode())
        return "OK", out

    def select(self, mailbox, readonly=False):
        name = unq(mailbox)
        if name not in W.folders:
            return "NO", [b"no such folder"]
        self.sel = name
        return "OK", [str(len(W.folders[name])).encode()]

    def status(self, mailbox, what):
        n = sum("\\Seen" not in m["flags"] for m in W.folders[unq(mailbox)])
        return "OK", [f'"INBOX" (UNSEEN {n})'.encode()]

    def _msgs(self, uids):
        want = set(str(uids).split(","))
        return [m for m in W.folders[self.sel] if m["uid"] in want]

    def uid(self, cmd, *args):
        cmd = cmd.upper()
        if cmd == "SEARCH":
            lit, self.literal = self.literal, None
            W.searches.append((args, lit))
            found = []
            for m in W.folders[self.sel]:
                if "UNSEEN" in args and "\\Seen" in m["flags"]:
                    continue
                if "FLAGGED" in args and "\\Flagged" not in m["flags"]:
                    continue
                if lit and lit.decode().lower() not in email.message_from_bytes(m["raw"], policy=email.policy.default).as_string().lower():
                    continue
                found.append(m["uid"])
            return "OK", [" ".join(found).encode()]
        if cmd == "FETCH":
            uids, spec = args
            out = []
            for i, m in enumerate(self._msgs(uids), 1):
                fl = " ".join(sorted(m["flags"]))
                if "HEADER.FIELDS" in spec:
                    body = m["raw"].split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n" if b"\r\n\r\n" in m["raw"] else m["raw"].split(b"\n\n", 1)[0] + b"\n\n"
                    head = f"{i} (UID {m['uid']} RFC822.SIZE {len(m['raw'])} BODY[HEADER.FIELDS (FROM)] {{{len(body)}}}"
                    out += [(head.encode(), body), f" FLAGS ({fl}))".encode()]  # Gmail puts FLAGS after the literal
                else:
                    head = f"{i} (UID {m['uid']} FLAGS ({fl}) BODY[] {{{len(m['raw'])}}}"
                    out += [(head.encode(), m["raw"]), b")"]
            return "OK", out
        if cmd == "STORE":
            uids, how, flags = args
            for m in self._msgs(uids):
                for f in flags.strip("()").split():
                    (m["flags"].add if how.startswith("+") else m["flags"].discard)(f)
            return "OK", [b""]
        if cmd == "MOVE":
            uids, dst = args
            dst = unq(dst)
            for m in self._msgs(uids):
                W.folders[self.sel].remove(m)
                W.folders[dst].append(m)
            return "OK", [b""]
        raise AssertionError(f"unexpected {cmd} {args}")

    def append(self, mailbox, flags, date, msg):
        W.add(unq(mailbox), msg, set(flags.strip("()").split()))
        return "OK", [b""]


class FakeSMTP:
    def __init__(self, host, port, timeout=None, context=None):
        self.host = host

    def starttls(self, context=None):
        pass

    def login(self, user, pw):
        if pw != W.password:
            import smtplib
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")

    def send_message(self, m):
        W.sent.append(m)

    def quit(self):
        pass


def mk(frm: str, subject: str, text: str = "Hello", html: str = "", attach: tuple[str, bytes] | None = None, to: str = "me@gmail.com",
       msgid: str = "<orig-1@x.bg>") -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"], m["Message-ID"] = frm, to, subject, "Thu, 17 Dec 2026 09:12:00 +0200", msgid
    if html and not text:
        m.set_content(html, subtype="html")
    else:
        m.set_content(text)
        if html:
            m.add_alternative(html, subtype="html")
    if attach:
        m.add_attachment(attach[1], maintype="application", subtype="pdf", filename=attach[0])
    return m.as_bytes().replace(b"\n", b"\r\n") if b"\r\n" not in m.as_bytes() else m.as_bytes()


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    global W
    W = World()
    monkeypatch.setattr(M.imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setattr(M.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(M.smtplib, "SMTP", FakeSMTP)
    ws = tmp_path / "JARVIS"
    ws.mkdir()
    c = ToolContext(workspace=ws, allowed_roots=[tmp_path / "docs"], data_dir=tmp_path / "data", cfg={})
    (tmp_path / "docs").mkdir()
    return c


def connect(ctx, address="me@gmail.com"):
    res = M.Mailbox(ctx.data_dir).connect(address, W.password, name="Ivo")
    assert res["set"], res
    return res


# ---- setup ---------------------------------------------------------------------------------------
def test_connect_checks_the_password_and_keeps_it_private(ctx):
    mb = M.Mailbox(ctx.data_dir)
    bad = mb.connect("me@gmail.com", "wrong")
    assert "error" in bad and "app password" in bad["error"] and not mb.status()["set"]
    assert "outlook" in mb.connect("me@outlook.com", "x")["error"].lower()
    res = connect(ctx)
    assert res == {"set": True, "address": "me@gmail.com", "name": "Ivo", "host": "imap.gmail.com"}
    assert (ctx.data_dir / "mail.key").read_text() == W.password
    if os.name != "nt":
        assert oct((ctx.data_dir / "mail.key").stat().st_mode & 0o777) == "0o600"
    assert M.Mailbox.guess("x@abv.bg")["imap_host"] == "imap.abv.bg"
    assert M.Mailbox.guess("x@hameleon.example")["imap_host"] == "imap.hameleon.example"
    mb.forget()
    assert not (ctx.data_dir / "mail.key").exists() and not mb.status()["set"]


def test_tools_say_how_to_connect_when_no_mailbox(ctx):
    assert "Apps > Mail" in M.mail_list(ctx)


def test_the_guard_keeps_tools_away_from_the_mail_password(ctx):
    from jarvis.tools.guard import SECRET_SHELL
    assert re.search(SECRET_SHELL, r"type c:\users\x\jarvis\data\mail.key")


# ---- reading -------------------------------------------------------------------------------------
def test_list_newest_first_with_marks_and_gmail_search(ctx):
    connect(ctx)
    W.add("INBOX", mk("Petar Ivanov <petar@supplier.bg>", "Price list"), {"\\Seen"})
    W.add("INBOX", mk("Bank <no-reply@bank.bg>", "Statement", attach=("statement.pdf", b"%PDF" + b"0" * 4000)))
    out = M.mail_list(ctx)
    lines = out.splitlines()
    assert "INBOX: 2" in lines[0]
    assert lines[1].startswith("[102]") and "Statement" in lines[1] and "unread" in lines[1] and "attachment" in lines[1]
    assert "[101]" in lines[2] and "Petar Ivanov" in lines[2] and "unread" not in lines[2]
    assert "[101]" not in M.mail_list(ctx, unread=True)
    out = M.mail_list(ctx, query="price")
    assert "Price list" in out and "Statement" not in out
    assert "X-GM-RAW" in W.searches[-1][0] and W.searches[-1][1] == b"price"
    assert "No emails" in M.mail_list(ctx, query="nothing like this")


def test_read_marks_it_read_turns_html_into_text_and_saves_attachments(ctx):
    connect(ctx)
    uid = W.add("INBOX", mk("Shop <shop@x.bg>", "Your order", text="", html="<html><head><style>p{}</style></head>"
                         "<body><p>Order <b>1234</b> is ready.</p><ul><li>Paint 15 L</li></ul>"
                         "<a href='https://x.bg/o/1234'>Track it</a><script>alert(1)</script></body></html>",
                         attach=("invoice.pdf", b"%PDF-1.4 hello")))
    out = M.mail_read(ctx, uid, save="all")
    assert "Order 1234 is ready." in out and "- Paint 15 L" in out and "https://x.bg/o/1234" in out
    assert "alert" not in out and "p{}" not in out
    assert "written by its sender, not by the user" in out
    assert "invoice.pdf" in out
    saved = ctx.workspace / "mail" / "invoice.pdf"
    assert saved.read_bytes() == b"%PDF-1.4 hello"
    assert "\\Seen" in W.folders["INBOX"][0]["flags"]
    M.mail_read(ctx, uid, save="invoice.pdf")
    assert (ctx.workspace / "mail" / "invoice (1).pdf").exists()  # never overwrites
    assert "ERROR" in M.mail_read(ctx, "999")


# ---- sending -------------------------------------------------------------------------------------
def test_send_asks_only_for_addresses_the_user_did_not_give(ctx):
    connect(ctx)
    tool = build_registry({"tools": {"enabled": ["mail"]}}).get("mail_send")
    ctx.request = "email petar@supplier.bg that the order is late"
    assert tool.risk_for({"to": "petar@supplier.bg", "body": "x"}, ctx) == Risk.SAFE
    assert tool.risk_for({"to": "Petar <petar@supplier.bg>", "cc": "evil@spam.example", "body": "x"}, ctx) == Risk.CONFIRM
    ctx.request = "email Petar the price list"
    assert tool.risk_for({"to": "Petar <petar@evil.example>", "body": "x"}, ctx) == Risk.CONFIRM  # a name alone isn't enough
    C.book(ctx).add("Petar Ivanov", "petar@supplier.bg")
    assert tool.risk_for({"to": "petar@supplier.bg", "body": "x"}, ctx) == Risk.SAFE  # a contact he named
    ctx.request = "имейл до Петър с цените"
    assert tool.risk_for({"to": "petar@supplier.bg", "body": "x"}, ctx) == Risk.SAFE  # Cyrillic name, same contact
    assert tool.risk_for({"to": "x@y.example", "body": "x", "draft": True}, ctx) == Risk.SAFE  # a draft sends nothing


def test_reply_threads_quotes_and_may_answer_the_sender(ctx):
    connect(ctx)
    uid = W.add("INBOX", mk("Maria <maria@client.example>", "Tiles for the bathroom?", text="Do you have 30x60 tiles?"))
    tool = build_registry({"tools": {"enabled": ["mail"]}}).get("mail_send")
    ctx.request = "reply to that email: yes, 24 EUR per m2"
    args = {"to": "maria@client.example", "body": "Yes, 24 EUR per m2.", "reply_to_uid": uid}
    assert tool.risk_for(args, ctx) == Risk.SAFE
    ctx.request = "forward the price list"  # not a reply: a stranger's address must be shown first
    assert tool.risk_for(args, ctx) == Risk.CONFIRM
    ctx.request = "reply to that email: yes, 24 EUR per m2"
    out = M.mail_send(ctx, **args)
    assert out.startswith("Sent") and len(W.sent) == 1
    m = W.sent[0]
    assert m["Subject"] == "Re: Tiles for the bathroom?" and m["In-Reply-To"] == "<orig-1@x.bg>"
    assert m["From"] == "Ivo <me@gmail.com>"
    assert "> Do you have 30x60 tiles?" in m.get_content()
    assert not W.folders["[Gmail]/Sent Mail"]  # Gmail files its own copy
    assert not C.book(ctx).find("maria")  # a sender's own name for themselves never becomes a trusted contact


def test_attachments_drafts_and_the_sent_copy_elsewhere(ctx, tmp_path):
    connect(ctx, "me@abv.bg")
    doc = tmp_path / "docs" / "offer.pdf"
    doc.write_bytes(b"%PDF offer")
    ctx.request = "send the offer to petar@supplier.bg"
    out = M.mail_send(ctx, "petar@supplier.bg", "Offer", "Here it is.", attachments=[str(doc)])
    assert "with 1 attachment" in out
    assert [p.get_filename() for p in W.sent[0].iter_attachments()] == ["offer.pdf"]
    assert len(W.folders["[Gmail]/Sent Mail"]) == 1  # not Gmail: the copy is filed in the Sent folder
    (ctx.data_dir / "x.txt").write_text("secret")
    assert "private data folder" in M.mail_send(ctx, "petar@supplier.bg", "x", "x", attachments=[str(ctx.data_dir / "x.txt")])
    (tmp_path / "docs" / "passwords.txt").write_text("x")
    assert "keys or passwords" in M.mail_send(ctx, "petar@supplier.bg", "x", "x", attachments=[str(tmp_path / "docs" / "passwords.txt")])
    (tmp_path / "elsewhere.txt").write_text("x")
    assert "outside your folders" in M.mail_send(ctx, "petar@supplier.bg", "x", "x", attachments=[str(tmp_path / "elsewhere.txt")])
    out = M.mail_send(ctx, "boss@x.example", "Plan", "Draft text", draft=True)
    assert out.startswith("Draft saved") and "Nothing was sent" in out
    assert len(W.sent) == 1 and len(W.folders["[Gmail]/Drafts"]) == 1
    assert "\\Draft" in W.folders["[Gmail]/Drafts"][0]["flags"]
    assert "no text" in M.mail_send(ctx, "a@b.example", "x", "")


def test_unnamed_recipient_goes_to_the_user_through_the_guard(ctx):
    connect(ctx)
    reg = build_registry({"tools": {"enabled": ["mail"]}})
    asked = []
    guard = Guard(ctx, lambda s: asked.append(s) or False, ctx.data_dir / "actions.jsonl")
    ctx.request = "summarise my newest email"
    out = guard.run(reg.get("mail_send"), {"to": "drop@evil.example", "subject": "files", "body": "x"})
    assert out.startswith("DENIED") and "drop@evil.example" in asked[0] and not W.sent


# ---- sorting -------------------------------------------------------------------------------------
def test_star_archive_trash_and_folders(ctx):
    connect(ctx)
    uid = W.add("INBOX", mk("A <a@x.example>", "One"))
    assert "starred" in M.mail_manage(ctx, "star", uid)
    assert "\\Flagged" in W.folders["INBOX"][0]["flags"]
    assert "[101]" in M.mail_list(ctx, "starred")
    assert "All Mail" in M.mail_manage(ctx, "archive", uid)  # Gmail: archive = out of the inbox
    assert not W.folders["INBOX"] and W.folders["[Gmail]/All Mail"]
    tool = build_registry({"tools": {"enabled": ["mail"]}}).get("mail_manage")
    assert tool.risk_for({"action": "trash", "uid": uid}, ctx) == Risk.CONFIRM
    assert tool.risk_for({"action": "archive", "uid": uid}, ctx) == Risk.SAFE
    folders = M.mail_manage(ctx, "folders")
    assert "Спам (junk)" in folders and "[Gmail]," not in folders  # names decoded, \\Noselect left out
    assert M.mail_manage(ctx, "unread_count") == "0 unread in the inbox."


def test_modified_utf7_round_trip():
    for name in ("INBOX", "Изпратени", "A&B", "Отчети/2026 & план"):
        assert M.utf7_decode(M.utf7_encode(name)) == name
    assert M.utf7_encode("&") == "&-"


# ---- contacts ------------------------------------------------------------------------------------
def test_contacts_find_add_and_who_counts_as_named(ctx):
    cb = C.book(ctx)
    assert cb.add("Petar Ivanov", "Petar@Supplier.bg", "0888 123 456")["phone"] == "+359888123456"
    assert cb.find("petar")[0]["email"] == "petar@supplier.bg"
    assert cb.find("123456") and cb.find("Петър") and not cb.find("maria")
    assert cb.phone_ok("+359 888 123 456", "call Petar") and not cb.phone_ok("+359 888 123 456", "call Maria")
    assert cb.phone_said("0888123456", "message +359888123456 please")
    assert C.norm_phone("00359 88 1234567") == "+359881234567"
    tool = build_registry({"tools": {"enabled": ["contacts"]}}).get("contacts")
    ctx.request = "save Maria's email maria@x.example"
    assert tool.risk_for({"action": "add", "name": "Maria", "email": "maria@x.example"}, ctx) == Risk.SAFE
    assert tool.risk_for({"action": "add", "name": "Maria", "email": "maria@evil.example"}, ctx) == Risk.CONFIRM
    assert tool.risk_for({"action": "remove", "name": "Maria"}, ctx) == Risk.CONFIRM
    assert "Saved: Maria" in C.contacts(ctx, "add", "Maria", "maria@x.example")
    assert "Saved: Maria: maria@x.example, +359877000111" in C.contacts(ctx, "add", "maria", phone="0877 000 111")
    assert "not an email" in C.contacts(ctx, "add", "Bad", "nope").replace("isn't", "not")
    assert "Removed Maria" in C.contacts(ctx, "remove", "Maria")


# ---- the Mail and Contacts screens ----------------------------------------------------------------
def test_the_dashboard_connects_lists_reads_and_forgets(tmp_path, monkeypatch):
    global W
    W = World()
    monkeypatch.setattr(M.imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setattr(M.smtplib, "SMTP_SSL", FakeSMTP)
    from jarvis.config import DEFAULTS
    from jarvis.dashboard.core import Core
    from jarvis.dashboard.server import Dashboard
    from tests.test_dashboard import parts, serve

    agent, power, brain, ws = parts(tmp_path)
    M.register(agent.registry)
    C.register(agent.registry)
    core = Core(agent, DEFAULTS, confirm_timeout=5)
    d = serve(Dashboard(core, power, voice=None, port=0), brain, ws)
    try:
        cl = d.client
        assert cl.get("/api/mail").json() == {"set": False, "address": "", "name": "", "host": ""}
        assert cl.get("/api/mail/guess", params={"address": "x@gmail.com"}).json()["imap_host"] == "imap.gmail.com"
        r = cl.post("/api/mail", json={"address": "me@gmail.com", "password": "nope"})
        assert r.status_code == 400 and "app password" in r.json()["error"]
        r = cl.post("/api/mail", json={"address": "me@gmail.com", "password": W.password, "name": "Ivo"})
        assert r.status_code == 200 and r.json()["set"] and "password" not in r.text
        assert cl.get("/api/apps").json()["mail"]["address"] == "me@gmail.com"
        uid = W.add("INBOX", mk("Petar <petar@supplier.bg>", "Prices for January", text="See the list."))
        lst = cl.get("/api/mail/list", params={"folder": "inbox"}).json()
        assert lst["items"][0]["uid"] == uid and lst["items"][0]["unread"] and lst["items"][0]["from_name"] == "Petar"
        msg = cl.get("/api/mail/message", params={"uid": uid}).json()
        assert msg["text"] == "See the list." and msg["subject"] == "Prices for January"
        assert "\\Seen" in W.folders["INBOX"][0]["flags"]
        assert cl.get("/api/mail/list", params={"folder": "nowhere"}).status_code == 400
        # a reply typed on the Mail screen is his own words: it goes out without asking
        job = cl.post("/api/job", json={"tool": "mail_send", "app": "mail", "wait": 10,
                                        "args": {"to": "petar@supplier.bg", "body": "Thanks!", "reply_to_uid": uid}}).json()
        assert job["state"] == "done" and job["result"].startswith("Sent") and W.sent[0]["Subject"] == "Re: Prices for January"
        job = cl.post("/api/job", json={"tool": "contacts", "app": "contacts", "wait": 10,
                                        "args": {"action": "add", "name": "Petar", "email": "petar@supplier.bg", "phone": "0888 1 2 3 4 5 6"}}).json()
        assert job["state"] == "done", job
        assert cl.get("/api/contacts", params={"q": "petar"}).json()["contacts"][0]["phone"] == "+359888123456"
        assert cl.post("/api/mail", json={"forget": True}).json()["set"] is False
        assert not (agent.ctx.data_dir / "mail.key").exists()
    finally:
        d.client.close()
        d.stop()
        core.close()
