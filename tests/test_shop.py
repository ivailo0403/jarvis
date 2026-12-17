"""The shop dashboard: sales, best sellers, stock, invoices and money gathered from the connected apps.
No network: every app is answered by httpx.MockTransport with the shapes their real APIs send."""

from __future__ import annotations

import datetime as dt
import json
import urllib.parse

import httpx
import pytest

from jarvis.tools import ToolContext, build_registry
from jarvis.tools import business as B
from jarvis.tools import shop as S
from jarvis.tools.registry import Risk

SOFIA = dt.timezone(dt.timedelta(hours=2))
NOW = dt.datetime(2026, 12, 17, 10, 0, tzinfo=SOFIA)  # a Thursday


def money(amount, cur="EUR"):
    return {"shopMoney": {"amount": f"{amount:.2f}", "currencyCode": cur}}


def li(title, qty, total):
    return {"title": title, "currentQuantity": qty, "discountedTotalSet": money(total)}


SHOPIFY_PAGES = [
    {"nodes": [
        {"name": "#1003", "createdAt": "2026-12-16T23:30:00Z", "cancelledAt": None, "displayFinancialStatus": "PAID",
         "displayFulfillmentStatus": "UNFULFILLED", "currentTotalPriceSet": money(60), "customer": {"numberOfOrders": "1"},
         "lineItems": {"nodes": [li("Wall paint 10 L", 1, 45), li("Roller", 1, 15)]}},
        {"name": "#1002", "createdAt": "2026-12-15T09:00:00Z", "cancelledAt": "2026-12-15T10:00:00Z",
         "displayFinancialStatus": "VOIDED", "displayFulfillmentStatus": "UNFULFILLED", "currentTotalPriceSet": money(999),
         "customer": {"numberOfOrders": "4"}, "lineItems": {"nodes": [li("Drill", 1, 999)]}}],
     "pageInfo": {"hasNextPage": True, "endCursor": "c1"}},
    {"nodes": [
        {"name": "#1001", "createdAt": "2026-12-11T08:00:00Z", "cancelledAt": None, "displayFinancialStatus": "PAID",
         "displayFulfillmentStatus": "FULFILLED", "currentTotalPriceSet": money(90), "customer": {"numberOfOrders": "3"},
         "lineItems": {"nodes": [li("Wall paint 10 L", 2, 90)]}}],
     "pageInfo": {"hasNextPage": False, "endCursor": None}},
]


class Shops:
    """Pretend Shopify, WooCommerce, Odoo, Akaunting and Chatwoot."""

    def __init__(self):
        self.seen: list[httpx.Request] = []
        self.woo_down = False
        self.odoo_bodies: dict[str, list] = {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.seen.append(req)
        host, p, q = req.url.host, req.url.path, dict(req.url.params)
        if host == "demo.myshopify.com":
            assert req.headers["x-shopify-access-token"] == "shpat_test"
            body = json.loads(req.content)
            if "orders(" in body["query"]:
                v = body["variables"]
                assert v["q"] == "created_at:>='2026-12-10T22:00:00Z' created_at:<'2026-12-17T22:00:00Z' test:false"
                return httpx.Response(200, json={"data": {"orders": SHOPIFY_PAGES[0 if v.get("after") is None else 1]}})
            assert body["variables"]["q"] == "inventory_quantity:<=3 product_status:ACTIVE"
            return httpx.Response(200, json={"data": {
                "productVariants": {"nodes": [
                    {"displayName": "Roller - 25 cm", "sku": "RL-25", "inventoryQuantity": 2, "inventoryItem": {"tracked": True}},
                    {"displayName": "Gift card", "sku": "", "inventoryQuantity": 0, "inventoryItem": {"tracked": False}}]},
                "ordersCount": {"count": 1}}})
        if host == "shop.example.com":
            if self.woo_down:
                return httpx.Response(401, json={"code": "woocommerce_rest_cannot_view", "message": "Sorry, you cannot list resources."})
            assert req.headers["authorization"].startswith("Basic ")
            if p == "/wp-json/wc/v3/reports/sales":
                assert q == {"date_min": "2026-12-11", "date_max": "2026-12-17"}
                return httpx.Response(200, json=[{"total_sales": "30.00", "total_orders": 2, "total_customers": 1,
                                                  "totals": {"2026-12-12": {"sales": "10.00", "orders": 1},
                                                             "2026-12-17": {"sales": "20.00", "orders": 1}}}])
            if p == "/wp-json/wc/v3/reports/top_sellers":
                return httpx.Response(200, json=[{"title": "Roller", "product_id": 7, "quantity": 3}])
            if p == "/wp-json/wc/v3/reports/orders/totals":
                return httpx.Response(200, json=[{"slug": "processing", "name": "Processing", "total": 2},
                                                 {"slug": "completed", "name": "Completed", "total": 40}])
            if p == "/wp-json/wc/v3/orders":
                return httpx.Response(200, json=[{"id": 51, "number": "51", "date_created_gmt": "2026-12-17T07:00:00",
                                                  "total": "20.00", "currency": "EUR", "status": "processing"}])
            if p == "/wp-json/wc-analytics/reports/stock":
                return httpx.Response(200, json=[{"id": 9, "name": "Brush set", "sku": "BR-1", "stock_quantity": 1}])
            if p == "/wp-json/wc/v3/products":
                assert q["stock_status"] == "outofstock"
                return httpx.Response(200, json=[{"id": 8, "name": "Tile glue 25 kg", "sku": "TG-25", "stock_quantity": 0}])
        if req.url.port == 8069:  # Odoo
            assert req.method == "POST" and req.headers["authorization"] == "Bearer od-key"
            model, method = p.split("/")[3:5]
            body = json.loads(req.content or b"{}")
            self.odoo_bodies.setdefault(f"{model}/{method}", []).append(body)
            if model == "sale.order":
                return httpx.Response(200, json=[{"id": 4, "name": "S00004", "date_order": "2026-12-12 08:15:00",
                                                  "amount_total": 100.0, "currency_id": [1, "EUR"]}])
            if model == "sale.order.line":
                return httpx.Response(200, json=[
                    {"product_id": [11, "Wall paint 10 L"], "product_uom_qty": 1.0, "price_total": 45.0, "display_type": False},
                    {"product_id": False, "product_uom_qty": 0, "price_total": 0, "display_type": "line_section"},
                    {"product_id": [12, "Cement 25 kg"], "product_uom_qty": 5.0, "price_total": 55.0, "display_type": False}])
            if model == "stock.picking":
                return httpx.Response(404, json={"name": "werkzeug.exceptions.NotFound", "message": "Model not found"})
            if model == "account.move":
                return httpx.Response(200, json=[
                    {"name": "INV/2026/0007", "amount_residual": 120.0, "invoice_date_due": "2026-12-02", "currency_id": [1, "EUR"]},
                    {"name": "INV/2026/0009", "amount_residual": 80.0, "invoice_date_due": "2026-12-30", "currency_id": [1, "EUR"]}])
            if model == "product.product":
                if body["domain"][0][0] == "is_storable":
                    return httpx.Response(422, json={"name": "builtins.ValueError", "message": "Invalid field product.product.is_storable"})
                return httpx.Response(200, json=[{"display_name": "[CM-25] Cement 25 kg", "qty_available": 0.0, "default_code": "CM-25"}])
        if req.url.port == 8070:  # Akaunting
            assert q.get("company_id") == "1"
            if p == "/api/transactions":
                kind = "income" if "type:income" in q["search"] else "expense"
                page = int(q["page"])
                rows = {"income": {1: [{"paid_at": "2026-12-16T10:00:00+02:00", "amount": 300.0, "currency_code": "EUR"},
                                       {"paid_at": "2026-12-01T10:00:00+02:00", "amount": 999.0, "currency_code": "EUR"}],
                                   2: [{"paid_at": "2026-12-12T10:00:00+02:00", "amount": 50.0, "currency_code": "EUR"}]},
                        "expense": {1: [{"paid_at": "2026-12-14T10:00:00+02:00", "amount": 120.5, "currency_code": "EUR"}]}}[kind]
                return httpx.Response(200, json={"data": rows.get(page, []), "meta": {"current_page": page, "last_page": len(rows)}})
            if p == "/api/documents":
                return httpx.Response(200, json={"data": [
                    {"document_number": "INV-00012", "status": "partial", "amount": 200.0, "amount_due": 50.0,
                     "due_at": "2026-12-20T00:00:00+02:00", "currency_code": "EUR"},
                    {"document_number": "INV-00010", "status": "paid", "amount": 70.0, "due_at": "2026-12-01", "currency_code": "EUR"}],
                    "meta": {"current_page": 1, "last_page": 1}})
            if p == "/api/accounts":
                return httpx.Response(200, json={"data": [{"name": "Cash", "current_balance": 1234.5, "currency_code": "EUR", "enabled": True},
                                                          {"name": "Old bank", "current_balance": 0, "currency_code": "EUR", "enabled": False}],
                                                 "meta": {"current_page": 1, "last_page": 1}})
        if req.url.port == 3030 and p == "/api/v1/accounts/7/conversations/meta":
            assert q == {"status": "open"}
            return httpx.Response(200, json={"meta": {"mine_count": 1, "assigned_count": 2, "unassigned_count": 3, "all_count": 5}})
        return httpx.Response(404, json={"message": "no such path " + p})


@pytest.fixture(autouse=True)
def _empty_cache():
    S._CACHE.clear()
    yield
    S._CACHE.clear()


def connected(tmp_path, apps=("shopify", "woocommerce", "odoo", "akaunting", "chatwoot")):
    fake = Shops()
    bz = B.Business(tmp_path / "data", transport=httpx.MockTransport(fake), is_windows=False)
    setup = {"shopify": ("https://demo.myshopify.com", "shpat_test", ""),
             "woocommerce": ("https://shop.example.com", "cs_secret", "ck_key"),
             "odoo": ("http://localhost:8069", "od-key", ""),
             "akaunting": ("http://localhost:8070", "pw", "me@shop.example"),
             "chatwoot": ("http://localhost:3030", "cw-token", "")}
    for app in apps:
        url, key, user = setup[app]
        res = bz.connect(app, url, key, user=user, account_id="7" if app == "chatwoot" else "", db="shop", check=False)
        assert "error" not in res, res
    return fake, bz


def test_periods_cover_whole_days_ending_today():
    d = dt.date(2026, 12, 17)
    assert S.period_range("today", d) == (d, d)
    assert S.period_range("7d", d) == (dt.date(2026, 12, 11), d)
    assert S.period_range("30d", d) == (dt.date(2026, 11, 18), d)
    assert S.period_range("month", d) == (dt.date(2026, 12, 1), d)


def test_one_report_from_every_app(tmp_path):
    fake, bz = connected(tmp_path)
    rep = S.Shop(bz, now=NOW).report("7d")
    assert [(x["app"], x["state"]) for x in rep["sources"]] == [(a, "ok") for a in S.SOURCES]
    s = rep["sales"]
    # Shopify 60 + 90 (the cancelled 999 left out), WooCommerce 30, Odoo 100
    assert s["revenue"] == 280.0 and s["orders"] == 5 and s["currency"] == "EUR" and s["average"] == 56.0
    days = {r["day"]: r["amount"] for r in s["by_day"]}
    assert len(days) == 7 and days["2026-12-17"] == 80.0  # 23:30 UTC on the 16th is the 17th in Sofia
    assert days["2026-12-11"] == 90.0 and days["2026-12-12"] == 110.0
    names = [p["name"] for p in s["products"]]
    assert names[0] == "Wall paint 10 L" and s["products"][0]["qty"] == 4 and s["products"][0]["amount"] == 180.0
    assert set(s["products"][0]["from"]) == {"shopify", "odoo"}
    assert next(p for p in s["products"] if p["name"] == "Roller")["qty"] == 4  # 1 from Shopify + 3 from WooCommerce
    assert s["new_customers"] == 2 and s["to_ship"] == 3  # Shopify 1 + WooCommerce 2; Odoo has no Inventory here
    assert [o["name"] for o in s["latest"]] == ["#51", "#1003", "S00004", "#1001"]
    assert [x["name"] for x in rep["stock"]] == ["Tile glue 25 kg", "[CM-25] Cement 25 kg", "Brush set", "Roller - 25 cm"]
    odoo = next(x for x in rep["sources"] if x["app"] == "odoo")
    assert odoo["skipped"] == ["deliveries"]
    u = rep["money"]["unpaid"]
    assert u["count"] == 3 and u["total"] == 250.0 and u["overdue"] == 1
    assert [i["name"] for i in u["list"]] == ["INV/2026/0007", "INV-00012", "INV/2026/0009"]
    assert rep["money"]["income"] == 350.0 and rep["money"]["expense"] == 120.5
    assert rep["money"]["accounts"] == [{"name": "Cash", "balance": 1234.5, "currency": "EUR"}]
    assert rep["inbox"] == 5
    # Odoo was asked for confirmed orders in the week, in UTC
    dom = fake.odoo_bodies["sale.order/search_read"][0]["domain"]
    assert ["date_order", ">=", "2026-12-10 22:00:00"] in dom and ["date_order", "<", "2026-12-17 22:00:00"] in dom
    # the stock question fell back to Odoo 17's "type = product"
    assert [b["domain"][0] for b in fake.odoo_bodies["product.product/search_read"]] == [["is_storable", "=", True], ["type", "=", "product"]]


def test_the_text_has_numbers_and_products_but_no_customer_names(tmp_path):
    _, bz = connected(tmp_path)
    text = S.summary(S.Shop(bz, now=NOW).report("7d"))
    assert "Sales €280.00 from 5 orders, €56.00 on average." in text
    assert "Wall paint 10 L (4, €180.00)" in text and "3 orders waiting to be sent" in text
    assert "Unpaid invoices: 3 for €250.00, 1 overdue." in text
    assert "Money in €350.00, out €120.50, net €229.50." in text
    assert "Customer inbox: 5 open conversations." in text
    assert "From: Shopify, WooCommerce, Odoo, Akaunting, Chatwoot." in text


def test_an_app_that_fails_is_named_and_the_rest_still_show(tmp_path):
    fake, bz = connected(tmp_path, ("shopify", "woocommerce"))
    fake.woo_down = True
    rep = S.Shop(bz, now=NOW).report("7d")
    woo = next(x for x in rep["sources"] if x["app"] == "woocommerce")
    assert woo["state"] == "error" and "401" in woo["why"]
    assert rep["sales"]["revenue"] == 150.0 and rep["sales"]["from"] == ["shopify"]
    assert next(x for x in rep["sources"] if x["app"] == "odoo")["state"] == "off"
    assert "WooCommerce didn't answer" in S.summary(rep)


def test_nothing_connected_says_where_to_connect(tmp_path):
    bz = B.Business(tmp_path / "data", is_windows=False)
    rep = S.Shop(bz, now=NOW).report("today")
    assert rep["sales"] is None and all(x["state"] == "off" for x in rep["sources"])
    assert "Apps > Business" in S.summary(rep)


def test_other_currencies_stay_out_of_the_total(tmp_path):
    fake, bz = connected(tmp_path, ("shopify", "odoo"))
    usd = json.loads(json.dumps(SHOPIFY_PAGES))
    for page in usd:
        for o in page["nodes"]:
            o["currentTotalPriceSet"]["shopMoney"]["currencyCode"] = "USD"

    def answer(req):
        if req.url.host == "demo.myshopify.com" and "orders(" in json.loads(req.content)["query"]:
            after = json.loads(req.content)["variables"].get("after")
            return httpx.Response(200, json={"data": {"orders": usd[0 if after is None else 1]}})
        return fake(req)

    bz.transport = httpx.MockTransport(answer)
    s = S.Shop(bz, now=NOW).report("7d")["sales"]
    # dollars from Shopify (150) outweigh euros from Odoo (100): the total is in dollars, the euros listed apart
    assert s["currency"] == "USD" and s["revenue"] == 150.0 and s["orders"] == 2
    assert s["other_currencies"] == {"EUR": 100.0}


def test_the_report_is_kept_five_minutes_unless_fresh(tmp_path):
    fake, bz = connected(tmp_path, ("chatwoot",))
    a = S.get_report(bz, "7d", now=NOW)
    n = len(fake.seen)
    b = S.get_report(bz, "7d", now=NOW)
    assert a is b and len(fake.seen) == n
    S.get_report(bz, "7d", fresh=True, now=NOW)
    assert len(fake.seen) == n + 1


def test_shopify_reads_every_page_and_stops_at_the_cap(tmp_path, monkeypatch):
    fake, bz = connected(tmp_path, ("shopify",))
    rep = S.Shop(bz, now=NOW).report("7d")
    order_calls = [json.loads(r.content)["variables"] for r in fake.seen if "orders(" in json.loads(r.content)["query"]]
    assert [v.get("after") for v in order_calls] == [None, "c1"]
    assert rep["sales"]["partial"] is False
    monkeypatch.setattr(S, "MAX_ORDER_PAGES", 1)
    assert S.Shop(bz, now=NOW).report("7d")["sales"]["partial"] is True


def test_the_tool_is_read_only_and_registered_with_business(tmp_path):
    reg = build_registry({"tools": {"enabled": []}})
    t = reg.tools["shop_report"]
    assert t.risk == Risk.SAFE
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg={})
    assert "No shop app is connected" in t.func(ctx, period="month")
    assert "shop_report" not in build_registry({"tools": {"enabled": [], "disabled": ["business"]}}).tools


def test_woocommerce_refunds_and_deletes_ask_and_customer_notes_need_a_send_word():
    assert B.destructive("woocommerce", "POST", "orders/51/refunds", {"amount": "10"})
    assert B.destructive("woocommerce", "POST", "products/batch", {"delete": [8]})
    assert B.destructive("woocommerce", "DELETE", "products/8")
    assert not B.destructive("woocommerce", "GET", "orders/51/refunds")
    assert not B.destructive("woocommerce", "PUT", "products/8", {"stock_quantity": 12})
    assert B.outward("woocommerce", "POST", "orders/51/notes", {"note": "Shipped today", "customer_note": True})
    assert not B.outward("woocommerce", "POST", "orders/51/notes", {"note": "packed", "customer_note": False})


def test_the_dashboard_serves_the_report(tmp_path):
    from jarvis.config import DEFAULTS
    from jarvis.dashboard.core import Core
    from jarvis.dashboard.server import Dashboard
    from tests.test_dashboard import parts, serve

    agent, power, brain, ws = parts(tmp_path)
    core = Core(agent, DEFAULTS, confirm_timeout=5)
    d = serve(Dashboard(core, power, voice=None, port=0), brain, ws)
    try:
        r = d.client.get("/api/shop?period=30d&low=x")
        assert r.status_code == 200
        rep = r.json()
        assert rep["period"] == "30d" and rep["low"] == S.LOW_STOCK and rep["sales"] is None
        assert {x["app"] for x in rep["sources"]} == set(S.SOURCES)
        assert d.client.get("/api/shop?period=forever").json()["period"] == "7d"
    finally:
        d.client.close()
        d.stop()
        core.close()
