"""The shop at a glance: sales, best sellers, stock running low, unpaid invoices and money in and out, from
whichever business apps are connected (Shopify, WooCommerce, Odoo, Akaunting, Chatwoot).

Everything here only reads. Each app is asked on its own thread; one that isn't connected or fails is listed
with the reason and the others still show. A report is kept for five minutes, so the Apps screen and JARVIS
can ask often without hammering the apps. Customer names never go into the text JARVIS reads, only numbers
and product names.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from .business import APPS, Business, BusinessError
from .registry import Registry, Tool, ToolContext, params

PERIODS = {"today": "Today", "7d": "Last 7 days", "30d": "Last 30 days", "month": "This month"}
SOURCES = ("shopify", "woocommerce", "odoo", "akaunting", "chatwoot")
SALES_APPS = ("shopify", "woocommerce", "odoo")
LOW_STOCK = 3  # this many left or fewer counts as running low
TTL = 300  # seconds a report is kept
MAX_ORDER_PAGES = 25  # Shopify: 20 orders a page, so up to 500 orders a report
SYMBOL = {"EUR": "€", "USD": "$", "GBP": "£", "BGN": "лв "}

_CACHE: dict[tuple[str, str, int], tuple[float, dict[str, Any]]] = {}
_LOCK = threading.Lock()


class _Gone(Exception):
    """A part of an app that isn't there (Odoo without its Inventory app, say): leave that part out."""


def period_range(period: str, today: dt.date) -> tuple[dt.date, dt.date]:
    """First and last day of the period, both included."""
    if period == "today":
        return today, today
    if period == "30d":
        return today - dt.timedelta(days=29), today
    if period == "month":
        return today.replace(day=1), today
    return today - dt.timedelta(days=6), today


def _num(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def money(amount: float, currency: str = "") -> str:
    s = f"{amount:,.2f}".replace(",", " ")
    sym = SYMBOL.get(currency.upper(), "")
    return f"{sym}{s}" if sym else f"{s} {currency}".strip()


def _utc(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _odoo_time(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _sales() -> dict[str, Any]:
    return {"revenue": 0.0, "orders": 0, "currency": "", "by_day": defaultdict(float), "products": {},
            "new_customers": None, "to_ship": None, "latest": [], "partial": False}


def _add_product(s: dict[str, Any], name: str, qty: float, amount: float | None) -> None:
    name = (name or "").strip() or "(no name)"
    p = s["products"].setdefault(name, [0.0, 0.0, amount is not None])
    p[0] += qty
    if amount is not None:
        p[1] += amount


class Shop:
    def __init__(self, bz: Business, now: dt.datetime | None = None, low: int = LOW_STOCK) -> None:
        self.bz = bz
        self.now = now if now is not None and now.tzinfo else (now or dt.datetime.now()).astimezone()
        self.tz = self.now.tzinfo
        self.low = max(0, int(low))

    # ---- the report ----------------------------------------------------------------------------------
    def report(self, period: str = "7d") -> dict[str, Any]:
        period = period if period in PERIODS else "7d"
        first, last = period_range(period, self.now.date())
        t0 = dt.datetime.combine(first, dt.time(0), self.tz)
        t1 = dt.datetime.combine(last + dt.timedelta(days=1), dt.time(0), self.tz)
        out: dict[str, Any] = {"period": period, "label": PERIODS[period], "from": first.isoformat(),
                               "to": last.isoformat(), "made": time.time(), "low": self.low, "sources": []}
        todo = [a for a in SOURCES if self.bz.connected(a)]
        parts: dict[str, dict[str, Any]] = {}
        errors: dict[str, str] = {}

        def one(app: str) -> None:
            try:
                parts[app] = getattr(self, "_" + app)(t0, t1, first, last)
            except BusinessError as e:
                errors[app] = str(e)
            except Exception as e:  # an app's odd answer must not take the whole screen down
                errors[app] = f"{APPS[app]['title']} gave an answer JARVIS couldn't read ({type(e).__name__})."

        if todo:
            with ThreadPoolExecutor(max_workers=len(todo)) as pool:
                list(pool.map(one, todo))
        for app in SOURCES:
            if app in parts:
                state, why = "ok", ""
            elif app in errors:
                state, why = "error", errors[app]
            else:
                state, why = "off", ""
            out["sources"].append({"app": app, "title": APPS[app]["title"], "state": state, "why": why,
                                   "skipped": parts.get(app, {}).get("skipped", [])})
        out.update(self._merge(parts, first, last))
        return out

    def _merge(self, parts: dict[str, dict[str, Any]], first: dt.date, last: dt.date) -> dict[str, Any]:
        sales = [(a, parts[a]["sales"]) for a in SALES_APPS if a in parts and parts[a].get("sales")]
        by_cur: dict[str, float] = defaultdict(float)
        for _, s in sales:
            by_cur[s["currency"] or "EUR"] += s["revenue"]
        cur = max(by_cur, key=by_cur.get) if by_cur else "EUR"
        days = [(first + dt.timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
        tot = {"revenue": 0.0, "orders": 0, "currency": cur, "by_day": {d: 0.0 for d in days}, "products": [],
               "new_customers": None, "to_ship": None, "latest": [], "partial": False, "other_currencies": {},
               "from": [a for a, _ in sales]}
        products: dict[str, list[Any]] = {}
        for app, s in sales:
            c = s["currency"] or "EUR"
            if c != cur:
                tot["other_currencies"][c] = round(tot["other_currencies"].get(c, 0.0) + s["revenue"], 2)
                continue
            tot["revenue"] += s["revenue"]
            tot["orders"] += s["orders"]
            for d, v in s["by_day"].items():
                if d in tot["by_day"]:
                    tot["by_day"][d] += v
            for name, (q, amt, has_amt) in s["products"].items():
                p = products.setdefault(name, [0.0, 0.0, True, set()])
                p[0] += q
                p[1] += amt
                p[2] = p[2] and has_amt
                p[3].add(app)
            for k in ("new_customers", "to_ship"):
                if s.get(k) is not None:
                    tot[k] = (tot[k] or 0) + s[k]
            tot["latest"] += [{**o, "app": app} for o in s["latest"]]
            tot["partial"] = tot["partial"] or s["partial"]
        tot["revenue"] = round(tot["revenue"], 2)
        tot["by_day"] = [{"day": d, "amount": round(v, 2)} for d, v in tot["by_day"].items()]
        tot["average"] = round(tot["revenue"] / tot["orders"], 2) if tot["orders"] else 0.0
        ranked = sorted(products.items(), key=lambda kv: (-kv[1][1], -kv[1][0], kv[0]))
        tot["products"] = [{"name": n, "qty": round(q, 3), "amount": round(a, 2) if has else None,
                            "from": sorted(src)} for n, (q, a, has, src) in ranked[:15]]
        if all(p["amount"] is None for p in tot["products"]):  # WooCommerce gives counts only
            tot["products"].sort(key=lambda p: -p["qty"])
        tot["latest"] = sorted(tot["latest"], key=lambda o: o.get("at", ""), reverse=True)[:10]

        stock = [dict(s, app=a) for a in ("shopify", "woocommerce", "odoo") if a in parts
                 for s in parts[a].get("stock", []) if s.get("qty") is None or s["qty"] <= self.low]
        stock.sort(key=lambda s: (s["qty"] if s["qty"] is not None else -1, s["name"]))

        inv = [dict(i, app=a) for a in ("odoo", "akaunting") if a in parts for i in parts[a].get("invoices", [])]
        inv.sort(key=lambda i: (i.get("due") or "9999", i["name"]))
        today = self.now.date().isoformat()
        for i in inv:
            i["overdue"] = bool(i.get("due")) and i["due"] < today
        unpaid = {"count": len(inv), "total": round(sum(i["left"] for i in inv if (i.get("currency") or cur) == cur), 2),
                  "overdue": sum(1 for i in inv if i["overdue"]), "currency": cur, "list": inv[:12],
                  "from": [a for a in ("odoo", "akaunting") if a in parts and "invoices" in parts[a]]}
        ak = parts.get("akaunting") or {}
        money_box = {"unpaid": unpaid, "income": ak.get("income"), "expense": ak.get("expense"),
                     "accounts": ak.get("accounts", []), "currency": ak.get("currency") or cur}
        inbox = (parts.get("chatwoot") or {}).get("open")
        return {"sales": tot if sales else None, "stock": stock[:30], "money": money_box, "inbox": inbox}

    # ---- talking to the apps -------------------------------------------------------------------------
    def _call(self, app: str, method: str, path: str, body: Any = None, query: dict | None = None) -> Any:
        code, data = self.bz.call(app, method, path, body, query)
        if code == 404:
            raise _Gone(path)
        if code >= 400:
            why = ""
            if isinstance(data, dict):
                why = data.get("message") or data.get("error") or (data.get("errors") or [""])[0] or ""
                if isinstance(why, dict):
                    why = why.get("message", "")
            raise BusinessError(f"{APPS[app]['title']} said no ({code}){': ' + str(why)[:200] if why else ''}.")
        return data

    def _try(self, skipped: list[str], label: str, fn: Callable[[], Any]) -> Any:
        """One part of an app (its stock, its invoices): if the app doesn't have it, note that and go on."""
        try:
            return fn()
        except (_Gone, BusinessError) as e:
            skipped.append(f"{label}: {e}" if isinstance(e, BusinessError) else label)
            return None

    def _local_day(self, stamp: str) -> str:
        """An ISO time from an app (UTC or with an offset) as this PC's calendar day."""
        s = (stamp or "").strip().replace(" ", "T")
        if not s:
            return ""
        try:
            t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return s[:10]
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        return t.astimezone(self.tz).date().isoformat()

    # Shopify ----------------------------------------------------------------------------------------
    def _gql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(3):
            data = self._call("shopify", "POST", "graphql.json", {"query": query, "variables": variables})
            errs = data.get("errors") if isinstance(data, dict) else None
            if errs:
                first = errs[0] if isinstance(errs, list) and errs else {"message": str(errs)}
                code = ((first.get("extensions") or {}).get("code") if isinstance(first, dict) else "") or ""
                if code == "THROTTLED" and attempt < 2:
                    time.sleep(1.5)
                    continue
                msg = first.get("message", str(first)) if isinstance(first, dict) else str(first)
                if "access denied" in msg.lower() or code == "ACCESS_DENIED":
                    raise BusinessError("Shopify refused: the app needs the read_orders and read_products scopes.")
                raise BusinessError(f"Shopify: {msg[:200]}")
            return (data or {}).get("data") or {}
        raise BusinessError("Shopify is busy (too many requests): try again in a minute.")

    SHOPIFY_ORDERS = """query($q: String!, $after: String) {
  orders(first: 20, after: $after, query: $q, sortKey: CREATED_AT, reverse: true) {
    nodes { name createdAt cancelledAt displayFinancialStatus displayFulfillmentStatus
      currentTotalPriceSet { shopMoney { amount currencyCode } }
      customer { numberOfOrders }
      lineItems(first: 10) { nodes { title currentQuantity discountedTotalSet { shopMoney { amount } } } } }
    pageInfo { hasNextPage endCursor }
  }
}"""
    SHOPIFY_STOCK = """query($q: String!, $ship: String!) {
  productVariants(first: 30, query: $q, sortKey: INVENTORY_QUANTITY) {
    nodes { displayName sku inventoryQuantity inventoryItem { tracked } } }
  ordersCount(query: $ship) { count }
}"""

    def _shopify(self, t0: dt.datetime, t1: dt.datetime, first: dt.date, last: dt.date) -> dict[str, Any]:
        s, skipped = _sales(), []
        q = f"created_at:>='{_utc(t0)}' created_at:<'{_utc(t1)}' test:false"
        after = None
        for page in range(MAX_ORDER_PAGES):
            conn = (self._gql(self.SHOPIFY_ORDERS, {"q": q, "after": after}).get("orders") or {})
            for o in conn.get("nodes") or []:
                if o.get("cancelledAt"):
                    continue
                m = ((o.get("currentTotalPriceSet") or {}).get("shopMoney") or {})
                amount = _num(m.get("amount"))
                s["currency"] = s["currency"] or m.get("currencyCode") or ""
                s["revenue"] += amount
                s["orders"] += 1
                day = self._local_day(o.get("createdAt", ""))
                s["by_day"][day] += amount
                if o.get("customer") and str((o["customer"] or {}).get("numberOfOrders")) == "1":
                    s["new_customers"] = (s["new_customers"] or 0) + 1
                for li in ((o.get("lineItems") or {}).get("nodes") or []):
                    qty = _num(li.get("currentQuantity"))
                    if qty:
                        _add_product(s, li.get("title", ""), qty,
                                     _num(((li.get("discountedTotalSet") or {}).get("shopMoney") or {}).get("amount")))
                if len(s["latest"]) < 10:
                    s["latest"].append({"name": o.get("name", ""), "at": o.get("createdAt", ""), "total": amount,
                                        "currency": m.get("currencyCode", ""),
                                        "status": str(o.get("displayFulfillmentStatus") or "").replace("_", " ").lower(),
                                        "paid": str(o.get("displayFinancialStatus") or "").replace("_", " ").lower()})
            info = conn.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            after = info.get("endCursor")
        else:
            s["partial"] = True  # more orders than one report reads: the totals are the newest 500
        if s["new_customers"] is None and s["orders"]:
            s["new_customers"] = 0
        stock: list[dict[str, Any]] = []
        d = self._try(skipped, "stock", lambda: self._gql(self.SHOPIFY_STOCK, {
            "q": f"inventory_quantity:<={self.low} product_status:ACTIVE",
            "ship": "fulfillment_status:unshipped status:open test:false"}))
        if d:
            for v in ((d.get("productVariants") or {}).get("nodes") or []):
                if (v.get("inventoryItem") or {}).get("tracked") is False:
                    continue
                stock.append({"name": v.get("displayName", ""), "qty": v.get("inventoryQuantity"), "sku": v.get("sku") or ""})
            s["to_ship"] = ((d.get("ordersCount") or {}).get("count"))
        return {"sales": s, "stock": stock, "skipped": skipped}

    # WooCommerce ------------------------------------------------------------------------------------
    def _woocommerce(self, t0: dt.datetime, t1: dt.datetime, first: dt.date, last: dt.date) -> dict[str, Any]:
        s, skipped = _sales(), []
        rng = {"date_min": first.isoformat(), "date_max": last.isoformat()}
        rep = self._call("woocommerce", "GET", "reports/sales", query=rng)
        r = rep[0] if isinstance(rep, list) and rep else rep if isinstance(rep, dict) else {}
        s["revenue"] = _num(r.get("total_sales"))
        s["orders"] = int(_num(r.get("total_orders")))
        s["new_customers"] = int(_num(r.get("total_customers"))) if r.get("total_customers") is not None else None
        for day, v in (r.get("totals") or {}).items():
            if isinstance(v, dict):
                s["by_day"][str(day)[:10]] += _num(v.get("sales"))
        top = self._try(skipped, "best sellers", lambda: self._call("woocommerce", "GET", "reports/top_sellers", query=rng))
        for p in top or []:
            if isinstance(p, dict):
                _add_product(s, p.get("title") or p.get("name") or "", _num(p.get("quantity")), None)
        totals = self._try(skipped, "orders to ship", lambda: self._call("woocommerce", "GET", "reports/orders/totals"))
        for t in totals or []:
            if isinstance(t, dict) and t.get("slug") == "processing":
                s["to_ship"] = int(_num(t.get("total")))
        latest = self._try(skipped, "latest orders", lambda: self._call("woocommerce", "GET", "orders", query={
            "after": t0.isoformat(timespec="seconds"), "before": t1.isoformat(timespec="seconds"),
            "per_page": 10, "orderby": "date", "order": "desc"}))
        for o in latest or []:
            if not isinstance(o, dict):
                continue
            s["currency"] = s["currency"] or o.get("currency", "")
            s["latest"].append({"name": "#" + str(o.get("number", o.get("id", ""))),
                                "at": o.get("date_created_gmt", "") + ("Z" if o.get("date_created_gmt") else ""),
                                "total": _num(o.get("total")), "currency": o.get("currency", ""),
                                "status": str(o.get("status", "")).replace("-", " "), "paid": ""})
        if not s["currency"]:
            cur = self._try(skipped, "currency", lambda: self._call("woocommerce", "GET", "data/currencies/current"))
            s["currency"] = (cur or {}).get("code", "") if isinstance(cur, dict) else ""
        stock: list[dict[str, Any]] = []
        low = self._try(skipped, "low stock", lambda: self._call(
            "woocommerce", "GET", "/wp-json/wc-analytics/reports/stock", query={"type": "lowstock", "per_page": 30}))
        out_of = self._try(skipped, "out of stock", lambda: self._call(
            "woocommerce", "GET", "products", query={"stock_status": "outofstock", "per_page": 30, "status": "publish"}))
        seen = set()
        for p in (out_of or []) + (low or []):
            if isinstance(p, dict) and p.get("id") not in seen:
                seen.add(p.get("id"))
                q = p.get("stock_quantity")
                stock.append({"name": p.get("name", ""), "qty": int(q) if isinstance(q, (int, float)) else 0,
                              "sku": p.get("sku") or ""})
        return {"sales": s, "stock": stock, "skipped": skipped}

    # Odoo ---------------------------------------------------------------------------------------------
    def _odoo(self, t0: dt.datetime, t1: dt.datetime, first: dt.date, last: dt.date) -> dict[str, Any]:
        s, skipped = _sales(), []
        part: dict[str, Any] = {"skipped": skipped}
        orders = self._try(skipped, "sales", lambda: self._call("odoo", "POST", "sale.order/search_read", {
            "domain": [["state", "in", ["sale", "done"]], ["date_order", ">=", _odoo_time(t0)],
                       ["date_order", "<", _odoo_time(t1)]],
            "fields": ["name", "date_order", "amount_total", "currency_id"], "order": "date_order desc", "limit": 5000}))
        if orders is not None:
            ids = []
            for o in orders:
                amount = _num(o.get("amount_total"))
                cur = o.get("currency_id")
                s["currency"] = s["currency"] or (cur[1] if isinstance(cur, list) and len(cur) > 1 else "")
                s["revenue"] += amount
                s["orders"] += 1
                s["by_day"][self._local_day(str(o.get("date_order", "")))] += amount
                ids.append(o.get("id"))
                if len(s["latest"]) < 10:
                    at = str(o.get("date_order", "")).replace(" ", "T")
                    s["latest"].append({"name": o.get("name", ""), "at": at + "Z" if at else "", "total": amount,
                                        "currency": s["currency"], "status": "confirmed", "paid": ""})
            if ids:
                lines = self._try(skipped, "products sold", lambda: self._call("odoo", "POST", "sale.order.line/search_read", {
                    "domain": [["order_id", "in", ids]], "fields": ["product_id", "product_uom_qty", "price_total", "display_type"],
                    "limit": 20000}))
                for li in lines or []:
                    if li.get("display_type") or not li.get("product_id"):
                        continue
                    prod = li["product_id"]
                    _add_product(s, prod[1] if isinstance(prod, list) else str(prod), _num(li.get("product_uom_qty")),
                                 _num(li.get("price_total")))
            part["sales"] = s
            s["to_ship"] = self._try(skipped, "deliveries", lambda: self._call("odoo", "POST", "stock.picking/search_count", {
                "domain": [["picking_type_code", "=", "outgoing"], ["state", "in", ["confirmed", "waiting", "assigned"]]]}))
        inv = self._try(skipped, "invoices", lambda: self._call("odoo", "POST", "account.move/search_read", {
            "domain": [["move_type", "=", "out_invoice"], ["state", "=", "posted"],
                       ["payment_state", "in", ["not_paid", "partial"]]],
            "fields": ["name", "amount_residual", "invoice_date_due", "currency_id"], "order": "invoice_date_due asc",
            "limit": 200}))
        if inv is not None:
            part["invoices"] = [{"name": i.get("name", ""), "left": _num(i.get("amount_residual")),
                                 "due": i.get("invoice_date_due") or "",
                                 "currency": (i.get("currency_id") or [0, ""])[1] if isinstance(i.get("currency_id"), list) else ""}
                                for i in inv]
        fields = ["display_name", "qty_available", "default_code"]
        stock = self._try([], "stock", lambda: self._call("odoo", "POST", "product.product/search_read", {
            "domain": [["is_storable", "=", True], ["qty_available", "<=", self.low]], "fields": fields,
            "order": "qty_available asc", "limit": 30}))
        if stock is None:  # Odoo 17 and older mark stocked products with type "product"
            stock = self._try(skipped, "stock", lambda: self._call("odoo", "POST", "product.product/search_read", {
                "domain": [["type", "=", "product"], ["qty_available", "<=", self.low]], "fields": fields,
                "order": "qty_available asc", "limit": 30}))
        part["stock"] = [{"name": p.get("display_name", ""), "qty": p.get("qty_available"), "sku": p.get("default_code") or ""}
                         for p in stock or []]
        return part

    # Akaunting ----------------------------------------------------------------------------------------
    def _ak_list(self, path: str, query: dict[str, Any], pages: int = 10) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for page in range(1, pages + 1):
            data = self._call("akaunting", "GET", path, query={**query, "limit": 100, "page": page})
            batch = (data or {}).get("data") if isinstance(data, dict) else data
            rows += [r for r in batch or [] if isinstance(r, dict)]
            meta = (data or {}).get("meta") if isinstance(data, dict) else None
            if not batch or not meta or int(meta.get("current_page", page)) >= int(meta.get("last_page", page)):
                break
        return rows

    def _akaunting(self, t0: dt.datetime, t1: dt.datetime, first: dt.date, last: dt.date) -> dict[str, Any]:
        skipped: list[str] = []
        part: dict[str, Any] = {"skipped": skipped}
        lo, hi = first.isoformat(), last.isoformat()
        totals = {"income": 0.0, "expense": 0.0}
        cur = ""
        def listed(path: str, search: str, plain: str) -> list[dict[str, Any]]:
            try:
                return self._ak_list(path, {"search": search})
            except BusinessError:  # an older Akaunting may not search by these: ask plainly, filter here
                return self._ak_list(path, {"search": plain})

        for kind in ("income", "expense"):
            rows = self._try(skipped, kind, lambda kind=kind: listed(
                "transactions", f"type:{kind} paid_at>={lo} paid_at<={hi}", f"type:{kind}"))
            for r in rows or []:
                day = str(r.get("paid_at", ""))[:10]
                if lo <= day <= hi:  # checked again here in case the search ignored the dates
                    totals[kind] += _num(r.get("amount"))
                    cur = cur or r.get("currency_code", "")
            part[kind] = round(totals[kind], 2) if rows is not None else None
        docs = self._try(skipped, "invoices", lambda: listed(
            "documents", "type:invoice status:sent,viewed,partial", "type:invoice"))
        if docs is not None:
            inv = []
            for d in docs:
                if str(d.get("status", "")).lower() not in ("sent", "viewed", "partial", "overdue"):
                    continue
                if d.get("amount_due") is not None:
                    left = _num(d.get("amount_due"))
                else:
                    left = _num(d.get("amount")) - _num(d.get("paid"))
                inv.append({"name": d.get("document_number", ""), "left": round(left, 2),
                            "due": str(d.get("due_at", ""))[:10], "currency": d.get("currency_code", "")})
            part["invoices"] = inv
        accounts = self._try(skipped, "bank accounts", lambda: self._ak_list("accounts", {}, pages=2))
        part["accounts"] = [{"name": a.get("name", ""), "balance": _num(a.get("current_balance", a.get("balance"))),
                             "currency": a.get("currency_code", "")}
                            for a in accounts or [] if a.get("enabled", True) not in (False, 0, "0")]
        part["currency"] = cur or (part["accounts"][0]["currency"] if part["accounts"] else "")
        return part

    # Chatwoot -----------------------------------------------------------------------------------------
    def _chatwoot(self, t0: dt.datetime, t1: dt.datetime, first: dt.date, last: dt.date) -> dict[str, Any]:
        data = self._call("chatwoot", "GET", "conversations/meta", query={"status": "open"})
        meta = (data or {}).get("meta") or {}
        return {"open": int(_num(meta.get("all_count", meta.get("assigned_count", 0)))) if meta else None}


# ---- cache, text and the tool ------------------------------------------------------------------------
def get_report(bz: Business, period: str = "7d", fresh: bool = False, low: int = LOW_STOCK,
               now: dt.datetime | None = None) -> dict[str, Any]:
    key = (str(bz.data_dir), period, low)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and not fresh and time.time() - hit[0] < TTL:
            return hit[1]
    rep = Shop(bz, now=now, low=low).report(period)
    with _LOCK:
        _CACHE[key] = (time.time(), rep)
    return rep


def summary(rep: dict[str, Any]) -> str:
    """The report as a few plain sentences: numbers and product names, no customer names."""
    on = [s for s in rep["sources"] if s["state"] == "ok"]
    bad = [s for s in rep["sources"] if s["state"] == "error"]
    if not on and not bad:
        return ("No shop app is connected yet, so there's nothing to report. Connect Shopify, WooCommerce or Odoo "
                "(and Akaunting for the money side) on Apps > Business.")
    lines = [f"Shop, {rep['label'].lower()} ({rep['from']} to {rep['to']}):"]
    s = rep.get("sales")
    if s:
        c = s["currency"]
        line = f"Sales {money(s['revenue'], c)} from {s['orders']} order{'s' if s['orders'] != 1 else ''}"
        if s["orders"]:
            line += f", {money(s['average'], c)} on average"
        if s.get("other_currencies"):
            line += " (plus " + ", ".join(money(v, k) for k, v in s["other_currencies"].items()) + ")"
        lines.append(line + ".")
        extra = []
        if s.get("new_customers"):
            extra.append(f"{s['new_customers']} new customer{'s' if s['new_customers'] != 1 else ''}")
        if s.get("to_ship"):
            extra.append(f"{s['to_ship']} order{'s' if s['to_ship'] != 1 else ''} waiting to be sent")
        if extra:
            lines.append(", ".join(extra).capitalize() + ".")
        if s["products"]:
            lines.append("Best sellers: " + "; ".join(
                f"{p['name']} ({p['qty']:g}{', ' + money(p['amount'], c) if p['amount'] is not None else ''})"
                for p in s["products"][:5]) + ".")
        if s.get("partial"):
            lines.append("(Only the newest 500 Shopify orders were counted.)")
    if rep.get("stock"):
        lines.append(f"Running low ({rep['low']} or fewer left): " + "; ".join(
            f"{x['name']} {x['qty'] if x['qty'] is not None else '?'}" for x in rep["stock"][:8]) + ".")
    m = rep.get("money") or {}
    u = m.get("unpaid") or {}
    if u.get("from"):
        if u["count"]:
            lines.append(f"Unpaid invoices: {u['count']} for {money(u['total'], u['currency'])}"
                         + (f", {u['overdue']} overdue" if u["overdue"] else "") + ".")
        else:
            lines.append("No unpaid invoices.")
    if m.get("income") is not None or m.get("expense") is not None:
        inc, exp = m.get("income") or 0.0, m.get("expense") or 0.0
        lines.append(f"Money in {money(inc, m['currency'])}, out {money(exp, m['currency'])}, "
                     f"net {money(inc - exp, m['currency'])}.")
    if m.get("accounts"):
        lines.append("Accounts: " + "; ".join(f"{a['name']} {money(a['balance'], a['currency'])}" for a in m["accounts"][:5]) + ".")
    if rep.get("inbox") is not None:
        lines.append(f"Customer inbox: {rep['inbox']} open conversation{'s' if rep['inbox'] != 1 else ''}.")
    lines.append("From: " + ", ".join(x["title"] for x in on) + "." if on else "")
    for b in bad:
        lines.append(f"{b['title']} didn't answer: {b['why']}")
    return "\n".join(x for x in lines if x)


def shop_report(ctx: ToolContext, period: str = "7d", fresh: bool = False) -> str:
    bz = Business(ctx.data_dir)
    return summary(get_report(bz, period if period in PERIODS else "7d", bool(fresh)))


def register(reg: Registry) -> None:
    reg.add(Tool(
        "shop_report",
        "How the shop is doing: sales, orders, best sellers, products running low, unpaid invoices, money in and out "
        "and open customer chats, from the connected business apps (Shopify, WooCommerce, Odoo, Akaunting, Chatwoot). "
        "Read-only. period: today, 7d (default), 30d or month (this month). fresh=true skips the 5-minute cache.",
        params([], period={"type": "string", "enum": list(PERIODS)}, fresh={"type": "boolean"}),
        shop_report))
