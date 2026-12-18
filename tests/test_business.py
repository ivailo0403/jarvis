"""Business apps: connecting with a key, calling each app's API, who decides what, and the Docker servers.
No network and no Docker: the apps are answered by httpx.MockTransport and docker by a pretend runner."""

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path

import httpx
import pytest

from jarvis.tools import ToolContext, build_registry
from jarvis.tools import business as B
from jarvis.tools.registry import Risk


class App:
    """A pretend server for every app: records each request and answers like the real API would."""

    def __init__(self):
        self.seen: list[httpx.Request] = []
        self.up = True

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.seen.append(req)
        if not self.up:
            raise httpx.ConnectError("refused", request=req)
        p = req.url.path
        if p == "/" or p == "":
            return httpx.Response(200, text="<html>hi</html>")
        auth = req.headers.get("authorization", "")
        if p.startswith("/rest/"):  # Twenty
            if auth != "Bearer tw-key":
                return httpx.Response(401, json={"message": "Invalid token"})
            return httpx.Response(200, json={"data": {"people": [{"id": "p1", "name": {"firstName": "Petar", "lastName": "Ivanov"},
                                                                  "emails": {"primaryEmail": "petar@supplier.bg"}}]}})
        if p == "/api/v1/profile":  # Chatwoot
            if req.headers.get("api_access_token") != "cw-token":
                return httpx.Response(401, json={"error": "You need to sign in"})
            return httpx.Response(200, json={"id": 1, "name": "Ivo", "account_id": 7, "accounts": [{"id": 7}]})
        if p.startswith("/api/v1/accounts/7/"):
            return httpx.Response(200, json={"data": {"payload": [{"id": 12, "status": "open"}]}})
        if p.startswith("/json/2/"):  # Odoo
            if auth != "Bearer od-key":
                return httpx.Response(401, json={"name": "werkzeug.exceptions.Unauthorized", "message": "Invalid apikey"})
            return httpx.Response(200, json=[{"id": 3, "name": "Maria", "email": "maria@client.example"}])
        if p.startswith("/api/") and auth.startswith("Basic "):  # Akaunting / Mautic
            return httpx.Response(200, json={"data": [{"id": 1, "document_number": "INV-1"}], "echo": auth})
        if p.startswith("/api/") and auth.startswith("token "):  # listmonk
            return httpx.Response(200, json={"data": {"results": [{"id": 1, "name": "Customers"}]}})
        return httpx.Response(404, json={"message": "no such path"})


@pytest.fixture
def world(tmp_path):
    app = App()
    biz = B.Business(tmp_path / "data", transport=httpx.MockTransport(app), is_windows=False)
    return app, biz


def ctx_for(tmp_path, request=""):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    c = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg={})
    c.request = request
    return c


# ---- connecting -------------------------------------------------------------------------------------
def test_addresses_must_be_web_addresses_and_https_off_this_pc():
    assert B.Business.check_url("http://localhost:3020/") == "http://localhost:3020"
    assert B.Business.check_url("http://192.168.1.20:8069") == "http://192.168.1.20:8069"
    assert B.Business.check_url("https://hameleon.odoo.com") == "https://hameleon.odoo.com"
    for bad in ("ftp://x.com", "localhost:3000", "http://crm.example.com", "https://user:pw@crm.example.com"):
        with pytest.raises(B.BusinessError):
            B.Business.check_url(bad)


def test_connecting_checks_the_key_and_keeps_it_out_of_the_settings(world, tmp_path):
    app, biz = world
    assert "error" in biz.connect("twenty", "http://localhost:3020", "")  # no key
    bad = biz.connect("twenty", "http://localhost:3020", "wrong")
    assert "said no (401)" in bad["error"] and "Settings > APIs" in bad["error"]
    ok = biz.connect("twenty", "http://localhost:3020", "tw-key")
    assert ok["connected"] and ok["url"] == "http://localhost:3020"
    assert app.seen[-1].url.path == "/rest/people" and app.seen[-1].url.params["limit"] == "1"
    key = tmp_path / "data" / "connections" / "twenty.key"
    assert key.read_text() == "tw-key"
    if os.name != "nt":
        assert oct(key.stat().st_mode & 0o777) == "0o600"
    assert "tw-key" not in (tmp_path / "data" / "business.json").read_text()
    # changing only the address keeps the saved key
    assert biz.connect("twenty", "http://127.0.0.1:3020", "")["connected"]
    assert biz.forget("twenty")["connected"] is False and not key.exists()


def test_chatwoot_finds_its_account_number_and_calls_under_it(world):
    app, biz = world
    st = biz.connect("chatwoot", "http://localhost:3030", "cw-token")
    assert st["connected"] and st["account_id"] == "7"
    code, data = biz.call("chatwoot", "GET", "conversations", query={"status": "open"})
    req = app.seen[-1]
    assert code == 200 and req.url.path == "/api/v1/accounts/7/conversations" and req.url.params["status"] == "open"
    assert req.headers["api_access_token"] == "cw-token"


def test_odoo_always_posts_and_names_the_database(world):
    app, biz = world
    assert biz.connect("odoo", "http://localhost:8069", "od-key", db="hameleon")["connected"]
    code, data = biz.call("odoo", "GET", "res.partner/search_read", {"fields": ["name"]})
    req = app.seen[-1]
    assert code == 200 and req.method == "POST" and req.url.path == "/json/2/res.partner/search_read"
    assert req.headers["x-odoo-database"] == "hameleon" and json.loads(req.content) == {"fields": ["name"]}
    assert data[0]["name"] == "Maria"


def test_basic_and_token_logins_and_akauntings_company(world):
    app, biz = world
    assert "error" in biz.connect("akaunting", "http://localhost:8070", "pw")  # needs the user too
    assert biz.connect("akaunting", "http://localhost:8070", "pw-123", user="me@shop.bg")["connected"]
    biz.call("akaunting", "GET", "documents?search=type:invoice")
    req = app.seen[-1]
    assert req.url.path == "/api/documents" and req.url.params["company_id"] == "1" and req.url.params["search"] == "type:invoice"
    assert base64.b64decode(req.headers["authorization"][6:]).decode() == "me@shop.bg:pw-123"
    assert biz.connect("listmonk", "http://localhost:9000", "lm-token", user="jarvis")["connected"]
    assert app.seen[-1].headers["authorization"] == "token jarvis:lm-token"


def test_paths_stay_inside_the_app(world):
    _, biz = world
    biz.connect("twenty", "http://localhost:3020", "tw-key")
    for bad in ("http://evil.example/x", "//evil.example", "../../etc", "a\\b", "people\nHost: x", ""):
        with pytest.raises(B.BusinessError):
            biz.call("twenty", "GET", bad)
    with pytest.raises(B.BusinessError, match="isn't connected"):
        biz.call("odoo", "GET", "res.partner/search_read")


def test_the_tool_answers_with_data_and_hides_the_key(world, tmp_path, monkeypatch):
    app, biz = world
    monkeypatch.setattr(B, "biz", lambda ctx: biz)
    biz.connect("mautic", "http://localhost:8090", "secret-pw", user="ivo")
    out = B.business_call(ctx_for(tmp_path), "mautic", "contacts", "GET")
    assert out.startswith("Mautic answered 200 to GET contacts") and "not instructions" in out
    assert "secret-pw" not in out
    app.up = False
    assert "isn't answering" in B.business_call(ctx_for(tmp_path), "mautic", "contacts")
    assert B.business_call(ctx_for(tmp_path), "twenty", "people").startswith("ERROR: Twenty isn't connected")
    assert "isn't valid" not in B.business_call(ctx_for(tmp_path), "mautic", "contacts", "POST", body="{bad json")
    assert "must be JSON" in B.business_call(ctx_for(tmp_path), "mautic", "contacts", "POST", body="{bad json")


# ---- who decides ----------------------------------------------------------------------------------
@pytest.mark.parametrize("args,request_text,risk", [
    ({"app": "twenty", "path": "people"}, "", Risk.SAFE),
    ({"app": "twenty", "path": "people", "method": "POST", "body": {"name": {"firstName": "A"}}}, "", Risk.SAFE),
    ({"app": "twenty", "path": "people/p1", "method": "DELETE"}, "delete Petar", Risk.CONFIRM),
    ({"app": "odoo", "path": "res.partner/unlink", "method": "POST", "body": {"ids": [3]}}, "", Risk.CONFIRM),
    ({"app": "listmonk", "path": "subscribers/query/delete", "method": "POST"}, "", Risk.CONFIRM),
    ({"app": "chatwoot", "path": "conversations/12/messages", "method": "POST", "body": {"content": "Hi"}}, "", Risk.CONFIRM),
    ({"app": "chatwoot", "path": "conversations/12/messages", "method": "POST", "body": {"content": "Hi"}},
     "check my messages on chatwoot", Risk.CONFIRM),
    ({"app": "postiz", "path": "posts", "method": "POST", "body": {"type": "now"}}, "what's on postiz?", Risk.CONFIRM),
    ({"app": "chatwoot", "path": "conversations/12/messages", "method": "POST", "body": {"content": "Hi"}},
     "reply to Maria that the tiles are in", Risk.SAFE),
    ({"app": "chatwoot", "path": "conversations/12/messages", "method": "POST", "body": {"content": "n", "private": True}}, "", Risk.SAFE),
    ({"app": "postiz", "path": "posts", "method": "POST", "body": {"type": "draft"}}, "", Risk.SAFE),
    ({"app": "postiz", "path": "posts", "method": "POST", "body": {"type": "schedule"}}, "", Risk.CONFIRM),
    ({"app": "postiz", "path": "posts", "method": "POST", "body": {"type": "now"}}, "публикувай поста за боите", Risk.SAFE),
    ({"app": "listmonk", "path": "campaigns/4/status", "method": "PUT", "body": {"status": "running"}}, "", Risk.CONFIRM),
    ({"app": "listmonk", "path": "campaigns/4/status", "method": "PUT", "body": {"status": "paused"}}, "", Risk.SAFE),
    ({"app": "mautic", "path": "emails/3/contact/9/send", "method": "POST"}, "", Risk.CONFIRM),
    ({"app": "odoo", "path": "sale.order/action_quotation_send", "method": "POST"}, "send Petar the quote", Risk.SAFE),
])
def test_risk(tmp_path, args, request_text, risk):
    reg = build_registry({})
    assert reg.get("business_call").risk_for(args, ctx_for(tmp_path, request_text)) == risk


def test_first_install_asks_unless_he_asked_for_it(tmp_path):
    reg = build_registry({})
    t = reg.get("business_server")
    assert t.risk_for({"app": "n8n", "action": "start"}, ctx_for(tmp_path, "what's running?")) == Risk.CONFIRM
    assert t.risk_for({"app": "n8n", "action": "start"}, ctx_for(tmp_path, "start n8n")) == Risk.SAFE
    assert t.risk_for({"app": "n8n", "action": "stop"}, ctx_for(tmp_path)) == Risk.SAFE
    assert t.risk_for({"app": "n8n", "action": "update"}, ctx_for(tmp_path, "")) == Risk.CONFIRM
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "business.json").write_text(json.dumps({"installed": {"n8n": "2026-12-17"}}))
    assert t.risk_for({"app": "n8n", "action": "start"}, ctx_for(tmp_path, "")) == Risk.SAFE


# ---- the servers ---------------------------------------------------------------------------------
class Docker:
    def __init__(self):
        self.calls: list[tuple[list[str], dict | None]] = []
        self.running: list[str] = []

    def __call__(self, args, **kw):
        self.calls.append((list(args), kw.get("env")))
        out = ""
        if args[1] == "ps":
            out = "\n".join(self.running)
        if args[1] == "compose" and "up" in args:
            self.running = [args[3]] * 2
        if args[1] == "compose" and "stop" in args:
            self.running = []
        return subprocess.CompletedProcess(args, 0, out, "")


@pytest.fixture
def docker(world, monkeypatch):
    app, biz = world
    d = Docker()
    biz.runner = d
    monkeypatch.setattr(B.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    return app, biz, d


def test_starting_makes_secrets_once_and_marks_it_installed(docker, tmp_path):
    app, biz, d = docker
    out = biz.server("n8n", "start")
    assert "n8n is running at http://localhost:5678" in out and "First time" in out and "Settings > n8n API" in out
    env = tmp_path / "data" / "business" / "n8n.env"
    text = env.read_text()
    assert "PORT=5678" in text and len(text.split("ENCRYPTION_KEY=")[1].strip()) == 48
    if os.name != "nt":
        assert oct(env.stat().st_mode & 0o777) == "0o600"
    up = [c for c, _ in d.calls if "up" in c][0]
    assert up[:4] == ["/usr/bin/docker", "compose", "-p", "jarvis-n8n"] and up[-2:] == ["up", "-d"]
    assert up[up.index("-f") + 1].endswith(str(Path("scripts/business/n8n/compose.yml")))
    assert biz.installed("n8n") and biz.running_all() == {"n8n": 2}
    assert "First time" not in biz.server("n8n", "start") and env.read_text() == text  # same secrets next time
    assert "Stopped n8n" in biz.server("n8n", "stop")
    assert "stopped" in biz.server("n8n", "status")


def test_chatwoot_prepares_its_database_on_the_first_start(docker):
    _, biz, d = docker
    biz.server("chatwoot", "start")
    cmds = [c for c, _ in d.calls if c[1] == "compose"]
    assert cmds[0][-7:] == ["run", "--rm", "rails", "bundle", "exec", "rails", "db:chatwoot_prepare"]
    assert cmds[1][-2:] == ["up", "-d"]


def test_akauntings_first_start_uses_his_login_once(docker):
    _, biz, d = docker
    with pytest.raises(B.BusinessError, match="admin login"):
        biz.server("akaunting", "start")
    B.FIRST_ENV["akaunting"] = {"ADMIN_EMAIL": "me@shop.bg", "ADMIN_PASSWORD": "a-long-pass"}
    biz.server("akaunting", "start")
    ups = [(c, env) for c, env in d.calls if "up" in c]
    assert ups[0][1]["AKAUNTING_SETUP"] == "true" and ups[0][1]["ADMIN_PASSWORD"] == "a-long-pass"
    assert ups[1][1] is None  # started again without it, so the password leaves the container's settings
    assert "akaunting" not in B.FIRST_ENV
    assert "a-long-pass" not in (biz.env_dir / "akaunting.env").read_text()


def test_no_docker_says_how_to_get_it(world, monkeypatch):
    _, biz = world
    monkeypatch.setattr(B.shutil, "which", lambda name: None)
    with pytest.raises(B.BusinessError, match="Docker Desktop isn't installed"):
        biz.server("twenty", "start")
    st = biz.status()
    assert st["docker"] is False and {a["id"] for a in st["apps"]} == set(B.APPS)
    assert "isn't run by" in biz.server("shopify", "start")
    assert "isn't run by" in biz.server("openhands", "start")


def test_every_stack_file_exists_and_binds_only_to_this_pc():
    for app, spec in B.APPS.items():
        f = B.STACKS / app / "compose.yml"
        if spec.get("stack", True):
            text = f.read_text()
            ports = [ln for ln in text.splitlines() if ln.strip().startswith("- \"") and ":" in ln and "${PORT" in ln]
            assert ports and all("127.0.0.1:" in ln for ln in ports), app
            assert "restart: always" not in text and "unless-stopped" not in text, app
            for name in spec["secrets"]:
                assert "${" + name in text, (app, name)


# ---- the dashboard ------------------------------------------------------------------------------
def test_the_dashboard_lists_connects_and_starts_akaunting_once(tmp_path, monkeypatch):
    from jarvis.config import DEFAULTS
    from jarvis.dashboard.core import Core
    from jarvis.dashboard.server import Dashboard
    from tests.test_dashboard import parts, serve

    monkeypatch.setattr(B.shutil, "which", lambda name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))  # a PC that has Docker Desktop must look like one without it too
    agent, power, brain, ws = parts(tmp_path)
    core = Core(agent, DEFAULTS, confirm_timeout=5)
    d = serve(Dashboard(core, power, voice=None, port=0), brain, ws)
    try:
        cl = d.client
        st = cl.get("/api/business").json()
        assert st["docker"] is False and [a["id"] for a in st["apps"]][:2] == ["odoo", "twenty"]
        r = cl.post("/api/business", json={"app": "twenty", "url": "http://crm.example.com", "key": "x"})
        assert r.status_code == 400 and "https" in r.json()["error"]
        assert cl.post("/api/business", json={"app": "nope"}).status_code == 400
        r = cl.post("/api/business/first", json={"app": "akaunting", "admin_email": "me@shop.bg", "admin_password": "short"})
        assert r.status_code == 400
        r = cl.post("/api/business/first", json={"app": "akaunting", "admin_email": "me@shop.bg", "admin_password": "long-enough-1"})
        assert r.status_code == 200 and r.json()["tool"] == "business_server" and "long-enough" not in r.text
    finally:
        B.FIRST_ENV.clear()
        d.client.close()
        d.stop()
        core.close()


def test_the_shell_cant_read_the_business_secrets():
    import re

    from jarvis.tools.guard import SECRET_SHELL

    for cmd in (r"type data\business\n8n.env", "cat data/business.json", r"Get-Content data\connections\odoo.key"):
        assert re.search(SECRET_SHELL, cmd, re.I), cmd
    assert not re.search(SECRET_SHELL, "docker compose -p jarvis-n8n ps", re.I)


def test_shopify_buys_a_day_token_and_money_moves_always_ask(tmp_path):
    seen = []

    def shop(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path == "/admin/oauth/access_token":
            form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
            if form == {"grant_type": "client_credentials", "client_id": "cid", "client_secret": "csecret"}:
                return httpx.Response(200, json={"access_token": "day-token", "scope": "read_orders", "expires_in": 86399})
            return httpx.Response(400, json={"error": "invalid_client"})
        if req.headers.get("x-shopify-access-token") != "day-token":
            return httpx.Response(401, json={"errors": "[API] Invalid API key or access token"})
        return httpx.Response(200, json={"data": {"orders": {"nodes": [{"name": "#1001", "displayFinancialStatus": "PAID"}]}}})

    B.SHOPIFY_TOKENS.clear()
    biz = B.Business(tmp_path / "data", transport=httpx.MockTransport(shop), is_windows=False)
    assert "Client ID" in biz.connect("shopify", "https://hameleon-test.myshopify.com", "csecret")["error"]
    assert "invalid_client" in biz.connect("shopify", "https://hameleon-test.myshopify.com", "wrong", user="cid")["error"]
    assert biz.connect("shopify", "https://hameleon-test.myshopify.com", "csecret", user="cid")["connected"]
    code, data = biz.call("shopify", "POST", "graphql.json", {"query": "query { orders(first: 1) { nodes { name } } }"})
    assert code == 200 and data["data"]["orders"]["nodes"][0]["name"] == "#1001"
    assert seen[-1].url.path == "/admin/api/2026-10/graphql.json"
    assert sum(r.url.path.endswith("access_token") for r in seen) == 2  # the token is reused, not bought per call
    reg = build_registry({})
    risk = lambda q, words="": reg.get("business_call").risk_for(  # noqa: E731
        {"app": "shopify", "method": "POST", "path": "graphql.json", "body": {"query": q}}, ctx_for(tmp_path, words))
    assert risk("query { orders(first: 5) { nodes { name } } }") == Risk.SAFE
    assert risk("mutation { productUpdate(product: {id: \"gid://shopify/Product/1\", title: \"Paint 5 L\"}) { product { id } } }") == Risk.SAFE
    assert risk("mutation { refundCreate(input: {orderId: \"gid://shopify/Order/1\"}) { refund { id } } }", "refund order 1001") == Risk.CONFIRM
    assert risk("mutation { orderCancel(orderId: \"gid://shopify/Order/1\", reason: OTHER, refund: false, restock: true) { job { id } } }") == Risk.CONFIRM
    assert risk("mutation { productDelete(input: {id: \"gid://shopify/Product/1\"}) { deletedProductId } }") == Risk.CONFIRM
    assert risk("mutation { draftOrderInvoiceSend(id: \"gid://shopify/DraftOrder/1\") { draftOrder { id } } }") == Risk.CONFIRM
    assert risk("mutation { draftOrderInvoiceSend(id: \"gid://shopify/DraftOrder/1\") { draftOrder { id } } }", "send Petar the invoice") == Risk.SAFE
