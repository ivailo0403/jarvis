"""Helpers for the store: exact sums, material amounts, and offers for customers.

A language model is poor at arithmetic, so anything with numbers goes through these tools:
- calculate: an exact calculator (prices, VAT, discounts, BGN/EUR at the fixed 1.95583).
- materials: how much paint, tiles, flooring, wallpaper, bagged products or concrete a job takes,
  rounded up to whole packs, with the assumptions written out for the customer.
- make_offer: a customer offer (оферта) as a Word file with items, VAT and totals. The store's
  own details come from config.yaml (store:), which never goes to GitHub. An offer is not an
  invoice: invoices have legal rules and come from the accounting program.
"""

from __future__ import annotations

import ast
import datetime as dt
import math
import operator
import re
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from .registry import Registry, Tool, ToolContext, params

BGN_PER_EUR = 1.95583  # fixed rate of the lev to the euro
VAT = 20.0  # Bulgarian standard VAT, %

# ---- calculate ----------------------------------------------------------------------------------
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"round": round, "ceil": math.ceil, "floor": math.floor, "sqrt": math.sqrt, "min": min, "max": max,
          "abs": abs}
_NAMES = {"pi": math.pi, "bgn": BGN_PER_EUR, "vat": VAT / 100}


def _eval(node: ast.AST):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        a, b = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(b) > 100 or abs(a) > 1e6):
            raise ValueError("number too large")
        return _OPS[type(node.op)](a, b)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS and not node.keywords:
        return _FUNCS[node.func.id](*[_eval(a) for a in node.args])
    if isinstance(node, ast.Name) and node.id in _NAMES:
        return _NAMES[node.id]
    raise ValueError("only numbers, + - * / ** ( ), %, round ceil floor sqrt min max abs, pi, bgn, vat")


def _number(x: float) -> str:
    if isinstance(x, int) or float(x).is_integer():
        return f"{int(x):,}".replace(",", " ")
    text = f"{x:,.10f}".rstrip("0").rstrip(".").replace(",", " ")
    return text if abs(x) >= 1e-6 else f"{x:.3g}"


def calculate(ctx: ToolContext, expression: str) -> str:
    expr = str(expression).strip()
    if not expr or len(expr) > 300:
        return "ERROR: give a calculation of up to 300 characters."
    e = expr.replace("×", "*").replace("÷", "/").replace("^", "**").replace("−", "-")
    if not re.search(r"[A-Za-z]\s*\(", e):  # no function calls: a comma is a decimal comma (1,5 = 1.5)
        e = re.sub(r"(\d),(\d)", r"\1.\2", e)
    e = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", e)  # 20% = 0.2
    e = re.sub(r"(?<=\d)\s+(?=\d{3}\b)", "", e)  # 1 250 = 1250
    try:
        value = _eval(ast.parse(e, mode="eval"))
    except ZeroDivisionError:
        return "ERROR: division by zero."
    except (SyntaxError, ValueError, TypeError, OverflowError) as err:
        return f"ERROR: can't calculate '{expr}': {err}"
    out = f"{expr} = {_number(value)}"
    if isinstance(value, float) and abs(value) >= 0.01 and abs(value - round(value, 2)) > 1e-9:
        out += f" (≈ {value:.2f})"
    return out


# ---- materials ----------------------------------------------------------------------------------
def _f(x, default: float = 0.0) -> float:
    try:
        return float(str(x).replace(",", ".")) if x not in (None, "") else default
    except ValueError:
        return default


def _sizes(text, default: list[float]) -> list[float]:
    """'15, 5, 2.5', '15;5;2,5', '15 5 2,5' and '15,5,2.5' are lists; a lone '2,5' is two and a half."""
    t = str(text or "").strip()
    if "." in t or re.search(r",\s", t) or (t.count(",") > 1 and not re.search(r"[;\s/]", t)):
        parts = re.split(r"[,;\s/]+", t)  # a dot marks decimals, so every comma separates
    elif re.search(r"[;\s/]", t):
        parts = re.split(r"[;\s/]+", t)  # spaces or semicolons separate, a comma is a decimal comma
    elif re.fullmatch(r"\d+,\d", t):
        parts = [t]
    else:
        parts = t.split(",")
    found = [_f(x) for x in parts if re.fullmatch(r"\d+(?:[.,]\d+)?", x.strip())]
    return sorted({s for s in found if s > 0}, reverse=True) or default


def best_packs(need: float, sizes: list[float]) -> list[tuple[float, int]]:
    """The mix of pack sizes that covers `need` best: little left over, and few packs (bigger packs
    cost less per litre). Each extra pack counts as a tenth of the biggest pack left over."""
    unit = 0.25
    units = [max(1, round(s / unit)) for s in sizes]
    target = max(1, math.ceil(need / unit - 1e-9))
    top = target + max(units)
    best: list[tuple[int, tuple[int, ...]] | None] = [None] * (top + 1)
    best[0] = (0, tuple(0 for _ in sizes))
    for total in range(1, top + 1):
        for i, u in enumerate(units):
            prev = best[total - u] if total >= u else None
            if prev is not None:
                cand = (prev[0] + 1, tuple(c + (j == i) for j, c in enumerate(prev[1])))
                if best[total] is None or cand[0] < best[total][0]:
                    best[total] = cand
    penalty = max(sizes) / 10
    options = [(total * unit + penalty * b[0], b[0], b[1]) for total in range(target, top + 1) if (b := best[total])]
    if not options:
        return [(sizes[0], math.ceil(need / sizes[0]))]
    _, _, counts = min(options, key=lambda o: (o[0], o[1]))
    return [(s, n) for s, n in zip(sizes, counts) if n]


def _packs_text(packs: list[tuple[float, int]], unit: str) -> str:
    return " + ".join(f"{n} × {_number(s)} {unit}" for s, n in packs)


def _walls(a: dict) -> tuple[float, str]:
    if _f(a.get("area")):
        return _f(a["area"]), f"{_number(_f(a['area']))} m² given"
    L, W, H = _f(a.get("length")), _f(a.get("width")), _f(a.get("height"), 2.6)
    if not (L and W):
        raise ValueError("give area (m²), or the room's length and width (and height)")
    walls = 2 * (L + W) * H
    note = f"walls 2 × ({_number(L)} + {_number(W)}) × {_number(H)} m = {walls:.1f} m²"
    if _f(a.get("openings")):
        walls -= _f(a["openings"])
        note += f", minus {_number(_f(a['openings']))} m² of doors and windows"
    if a.get("ceiling"):
        walls += L * W
        note += f", plus ceiling {L * W:.1f} m²"
    return max(walls, 0.0), note


def _floor(a: dict) -> tuple[float, str]:
    if _f(a.get("area")):
        return _f(a["area"]), f"{_number(_f(a['area']))} m² given"
    L, W = _f(a.get("length")), _f(a.get("width"))
    if not (L and W):
        raise ValueError("give area (m²), or length and width")
    return L * W, f"{_number(L)} × {_number(W)} m = {L * W:.2f} m²"


def _piece_m2(text) -> float:
    nums = [_f(n) for n in re.findall(r"\d+(?:[.,]\d+)?", str(text or ""))]
    if len(nums) < 2:
        raise ValueError("give the tile size, like '30x60' (cm)")
    return nums[0] * nums[1] / 10000


def materials(ctx: ToolContext, kind: str, **a) -> str:
    kind = str(kind or "").lower()
    try:
        if kind == "paint":
            area, note = _walls(a)
            coats, cover = _f(a.get("coats"), 2), _f(a.get("coverage"), 10)
            waste = _f(a.get("waste"), 5)
            litres = area * coats / cover * (1 + waste / 100)
            packs = best_packs(litres, _sizes(a.get("sizes"), [15, 10, 5, 2.5, 1]))
            bought = sum(s * n for s, n in packs)
            return (f"Paint: {litres:.1f} L ({area:.1f} m² × {_number(coats)} coats ÷ {_number(cover)} m²/L, +{_number(waste)}%). "
                    f"Buy {_packs_text(packs, 'L')} = {_number(bought)} L. Area: {note}. "
                    f"Coverage is the can's own figure; a new or porous wall may need a primer first.")
        if kind == "tiles":
            area, note = _floor(a)
            waste = _f(a.get("waste"), 10)
            need = area * (1 + waste / 100)
            out = f"Tiles: {need:.2f} m² with {_number(waste)}% for cuts and breakage ({note})."
            if _f(a.get("pack")):
                out += f" Boxes of {_number(_f(a['pack']))} m²: {math.ceil(need / _f(a['pack']) - 1e-9)}."
            if a.get("piece"):
                out += f" Tiles of {a['piece']} cm: {math.ceil(need / _piece_m2(a['piece']) - 1e-9)} pieces."
            return out + " Diagonal laying or many corners: use 15%."
        if kind == "flooring":
            area, note = _floor(a)
            waste = _f(a.get("waste"), 7)
            need = area * (1 + waste / 100)
            out = f"Flooring: {need:.2f} m² with {_number(waste)}% for cuts ({note})."
            if _f(a.get("pack")):
                out += f" Packs of {_number(_f(a['pack']))} m²: {math.ceil(need / _f(a['pack']) - 1e-9)}."
            if _f(a.get("length")) and _f(a.get("width")):
                skirting = 2 * (_f(a["length"]) + _f(a["width"])) * 1.05
                out += f" Skirting: about {skirting:.1f} m (perimeter +5%, minus door widths)."
            return out + " Underlay: the same area as the floor."
        if kind == "wallpaper":
            H = _f(a.get("height"), 2.6)
            if _f(a.get("length")) and _f(a.get("width")):
                wall = 2 * (_f(a["length"]) + _f(a["width"]))
            elif _f(a.get("wall_width")):
                wall = _f(a["wall_width"])
            else:
                raise ValueError("give the room's length and width, or wall_width (m of wall to cover)")
            rw, rl, rep = _f(a.get("roll_width"), 0.53), _f(a.get("roll_length"), 10.05), _f(a.get("repeat")) / 100
            strip = H + rep + 0.1
            per_roll = int(rl // strip)
            if per_roll < 1:
                return f"ERROR: a {rl} m roll is shorter than one {strip:.2f} m strip."
            strips = math.ceil(wall / rw - 1e-9)
            rolls = math.ceil(strips / per_roll)
            return (f"Wallpaper: {rolls} rolls ({rw} × {rl} m): {strips} strips of {strip:.2f} m (height {_number(H)} m"
                    f"{f' + pattern repeat {_number(rep * 100)} cm' if rep else ''} + 10 cm to trim), {per_roll} strips per roll, "
                    f"for {wall:.1f} m of wall. Doors and windows aren't taken off, which leaves a spare for mistakes.")
        if kind == "bags":
            area, note = _floor(a)
            rate = _f(a.get("rate"))
            if not rate:
                raise ValueError("give rate: kg per m² from the bag (per m² per mm if you also give thickness)")
            mm = _f(a.get("thickness"))
            kg = area * rate * (mm or 1)
            waste = _f(a.get("waste"), 5)
            kg *= 1 + waste / 100
            bag = _f(a.get("bag"), 25)
            per = f"{_number(rate)} kg/m²" + (f"/mm × {_number(mm)} mm" if mm else "")
            return (f"{math.ceil(kg / bag - 1e-9)} bags of {_number(bag)} kg ({kg:.1f} kg: {area:.2f} m² × {per}, "
                    f"+{_number(waste)}%). Area: {note}.")
        if kind == "concrete":
            L, W, T = _f(a.get("length")), _f(a.get("width")), _f(a.get("thickness"))
            if not (L and W and T):
                raise ValueError("give length and width (m) and thickness (cm)")
            m3 = L * W * T / 100 * 1.05
            bag = _f(a.get("bag"), 25)
            bags = math.ceil(m3 * 2200 / bag - 1e-9)
            return (f"Concrete: {m3:.2f} m³ ({_number(L)} × {_number(W)} m × {_number(T)} cm, +5%). Ready-mixed dry concrete "
                    f"(about 2 200 kg per m³): {bags} bags of {_number(bag)} kg. Above about 1 m³, a mixer truck is usually cheaper.")
    except ValueError as e:
        return f"ERROR: {e}."
    return "ERROR: kind must be paint, tiles, flooring, wallpaper, bags or concrete."


# ---- offers -------------------------------------------------------------------------------------
LABELS = {
    "bg": {"title": "ОФЕРТА", "no": "№", "date": "Дата", "to": "За", "item": "Артикул", "qty": "Кол.", "unit": "Мярка",
           "price": "Ед. цена", "sum": "Сума", "net": "Общо без ДДС", "vat": "ДДС", "total": "Общо с ДДС",
           "discount": "Отстъпка", "subtotal": "Междинна сума", "valid": "Офертата е валидна до", "pcs": "бр.", "bgn": "Равностойност",
           "vat_id": "ДДС №", "phone": "Тел.", "email": "Имейл", "note": "Бележка"},
    "en": {"title": "OFFER", "no": "No.", "date": "Date", "to": "For", "item": "Item", "qty": "Qty", "unit": "Unit",
           "price": "Unit price", "sum": "Amount", "net": "Total excl. VAT", "vat": "VAT", "total": "Total incl. VAT",
           "discount": "Discount", "subtotal": "Subtotal", "valid": "Valid until", "pcs": "pcs", "bgn": "Equivalent",
           "vat_id": "VAT ID", "phone": "Phone", "email": "Email", "note": "Note"},
}


def _clean(text) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(text or "")).strip()


def _money(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ")


def _run(text: str, bold: bool = False, size: int = 20, color: str = "") -> str:
    props = '<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/>' + ("<w:b/>" if bold else "")
    props += (f'<w:color w:val="{color}"/>' if color else "") + f'<w:sz w:val="{size}"/>'
    return f'<w:r><w:rPr>{props}</w:rPr><w:t xml:space="preserve">{escape(_clean(text))}</w:t></w:r>'


def _para(text: str = "", bold: bool = False, size: int = 20, align: str = "", after: int = 80, color: str = "") -> str:
    ppr = f'<w:spacing w:after="{after}"/>' + (f'<w:jc w:val="{align}"/>' if align else "")
    return f"<w:p><w:pPr>{ppr}</w:pPr>{_run(text, bold, size, color) if text else ''}</w:p>"


def _cell(text: str, width: int, bold: bool = False, align: str = "", shade: str = "") -> str:
    tcpr = f'<w:tcW w:w="{width}" w:type="dxa"/>' + (f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>' if shade else "")
    return f"<w:tc><w:tcPr>{tcpr}</w:tcPr>{_para(text, bold, 19, align, 0)}</w:tc>"


def _table(rows: list[list[str]], widths: list[int], aligns: list[str]) -> str:
    border = "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="B0B7BD"/>'
                     for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
    grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in widths)
    xml = (f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/><w:tblBorders>{border}</w:tblBorders>'
           f'<w:tblCellMar><w:left w:w="80" w:type="dxa"/><w:right w:w="80" w:type="dxa"/></w:tblCellMar></w:tblPr>'
           f'<w:tblGrid>{grid}</w:tblGrid>')
    for i, row in enumerate(rows):
        head = i == 0
        xml += "<w:tr>" + "".join(_cell(c, w, head, "left" if head and a == "left" else a, "E8EDF0" if head else "")
                                  for c, w, a in zip(row, widths, aligns)) + "</w:tr>"
    return xml + "</w:tbl>"


def _docx(path: Path, body: str) -> None:
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    doc = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {ns}><w:body>{body}'
           '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" '
           'w:left="1134" w:header="567" w:footer="567" w:gutter="0"/></w:sectPr></w:body></w:document>')
    types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="xml" ContentType="application/xml"/>'
             '<Override PartName="/word/document.xml" '
             'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", doc)


def offer_totals(items: list[dict], prices: str = "net", vat: float = VAT, discount: float = 0.0) -> dict:
    """Line amounts and totals, rounded to cents the way a till does (each line, then the totals)."""
    lines = []
    for it in items:
        qty, price = _f(it.get("qty"), 1), _f(it.get("price"))
        lines.append({**it, "qty": qty, "price": price, "amount": round(qty * price + 1e-9, 2)})
    sub = round(sum(ln["amount"] for ln in lines), 2)
    disc = round(sub * discount / 100 + 1e-9, 2)
    after = round(sub - disc, 2)
    if prices == "gross":
        total = after
        net = round(total / (1 + vat / 100) + 1e-9, 2)
    else:
        net = after
        total = round(net * (1 + vat / 100) + 1e-9, 2)
    return {"lines": lines, "sub": sub, "discount": disc, "net": net, "vat": round(total - net, 2), "total": total}


def make_offer(ctx: ToolContext, customer: str = "", items: list | None = None, prices: str = "net", discount: float = 0,
               valid_days: int = 7, notes: str = "", lang: str = "bg", show_bgn: bool = False) -> str:
    if not isinstance(items, list) or not items:
        return "ERROR: give items: a list of {name, qty, unit, price}."
    items = [it for it in items if isinstance(it, dict) and _clean(it.get("name"))]
    if not items:
        return "ERROR: every item needs a name."
    if any(_f(it.get("price"), -1) < 0 for it in items):
        return "ERROR: every item needs its price (a number)."
    lang = "en" if str(lang).lower().startswith("en") else "bg"
    L = LABELS[lang]
    store = ctx.cfg.get("store") or {}
    vat = _f(store.get("vat"), VAT)
    cur = _clean(store.get("currency")) or "EUR"
    prices = "gross" if str(prices).lower() in ("gross", "incl", "with vat", "с ддс") else "net"
    t = offer_totals(items, prices, vat, _f(discount))
    today = dt.date.today()
    folder = ctx.workspace / "offers"
    folder.mkdir(parents=True, exist_ok=True)
    n = 1 + sum(1 for _ in folder.glob(f"Offer-{today:%Y%m%d}-*.docx"))
    number = f"{today:%Y%m%d}-{n}"
    who = re.sub(r"[^\w\- ]", "", _clean(customer), flags=re.U).strip().replace(" ", "-")[:40]
    path = folder / f"Offer-{number}{'-' + who if who else ''}.docx"

    body = ""
    if store.get("name"):
        body += _para(store["name"], True, 28, after=20, color="1F3A4D")
    contact = [store.get("address", ""), f"{L['phone']} {store['phone']}" if store.get("phone") else "",
               f"{L['email']} {store['email']}" if store.get("email") else "",
               f"{L['vat_id']} {store['vat_id']}" if store.get("vat_id") else ""]
    if any(contact):
        body += _para(" · ".join(c for c in contact if c), size=17, after=240, color="56636B")
    body += _para(f"{L['title']} {L['no']} {number}", True, 32, after=40)
    body += _para(f"{L['date']}: {today:%d.%m.%Y}", size=19, after=40)
    if _clean(customer):
        body += _para(f"{L['to']}: {customer}", size=19, after=200)
    rows = [[L["item"], L["qty"], L["unit"], f"{L['price']}, {cur}", f"{L['sum']}, {cur}"]]
    for ln in t["lines"]:
        rows.append([_clean(ln["name"]), _number(ln["qty"]), _clean(ln.get("unit")) or L["pcs"], _money(ln["price"]), _money(ln["amount"])])
    body += _table(rows, [4600, 900, 900, 1600, 1638], ["left", "right", "center", "right", "right"])
    tag = "" if prices == "net" else (" (с ДДС)" if lang == "bg" else " (incl. VAT)")
    sums = []
    if t["discount"]:
        sums.append((L["subtotal"], _money(t["sub"])))
        sums.append((f"{L['discount']} {_number(_f(discount))}%", f"-{_money(t['discount'])}"))
    sums += [(L["net"], _money(t["net"])), (f"{L['vat']} {_number(vat)}%", _money(t["vat"])), (L["total"], _money(t["total"]))]
    body += _para(after=60)
    for label, value in sums:
        last = label == L["total"]
        body += _para(f"{label}: {value} {cur}", last, 22 if last else 19, "right", 20)
    if show_bgn and cur == "EUR":
        body += _para(f"{L['bgn']}: {_money(t['total'] * BGN_PER_EUR)} BGN (1 EUR = {BGN_PER_EUR} BGN)", size=17,
                      align="right", color="56636B")
    body += _para(after=120)
    days = max(1, int(_f(valid_days, 7)))
    body += _para(f"{L['valid']}: {today + dt.timedelta(days=days):%d.%m.%Y}", size=19)
    if _clean(notes):
        body += _para(f"{L['note']}: {notes}", size=19)
    _docx(path, body)
    return (f"Offer {number} saved: {path}\n{len(t['lines'])} items; {L['net']}: {_money(t['net'])} {cur}, "
            f"{L['vat']}: {_money(t['vat'])}, {L['total']}: {_money(t['total'])} {cur}"
            + (f" (prices given{tag})" if tag else "") + ". open_app or read_file can open it.")


# ---- registration -------------------------------------------------------------------------------
def register(reg: Registry) -> None:
    num = {"type": "number"}
    reg.add(Tool("calculate", "Exact calculator: use it for every sum with prices, VAT, discounts, sizes or money. "
                 "Example: '89*3 + 6.5*2', '120*1.2', '45/bgn' (lev to euro), 'ceil(37.5/15)'. 20% means 0.2.",
                 params(["expression"], expression={"type": "string"}), calculate,
                 describe=lambda a: f"Calculate {a.get('expression', '')}"))
    reg.add(Tool("materials", "How much a job takes, rounded up to whole packs: kind paint (walls from length, width, "
                 "height, minus openings m², ceiling true/false; coats, coverage m²/L, sizes like '15,5,2.5'), tiles "
                 "(area or length+width, piece '30x60' cm, pack m² per box), flooring (area or length+width, pack m²), "
                 "wallpaper (length+width or wall_width, height, roll_width, roll_length, repeat cm), bags (adhesive, "
                 "plaster, putty, screed: area, rate kg/m² or kg/m²/mm with thickness mm, bag kg), concrete (length, "
                 "width m, thickness cm). waste % is optional.",
                 params(["kind"], kind={"type": "string", "enum": ["paint", "tiles", "flooring", "wallpaper", "bags", "concrete"]},
                        area=num, length=num, width=num, height=num, openings=num, ceiling={"type": "boolean"},
                        coats=num, coverage=num, sizes={"type": "string"}, piece={"type": "string"}, pack=num,
                        wall_width=num, roll_width=num, roll_length=num, repeat=num, rate=num, thickness=num,
                        bag=num, waste=num),
                 materials, describe=lambda a: f"Work out {a.get('kind', '')} amounts"))
    item = {"type": "object", "properties": {"name": {"type": "string"}, "qty": num, "unit": {"type": "string"},
                                              "price": num}, "required": ["name", "price"]}
    reg.add(Tool("make_offer", "Make a customer offer (оферта) as a Word file in the workspace's offers folder: items "
                 "with qty, unit and unit price, VAT and totals worked out exactly. prices: net (VAT added) or gross "
                 "(VAT included). lang bg or en. Not an invoice.",
                 params(["items"], customer={"type": "string"}, items={"type": "array", "items": item},
                        prices={"type": "string", "enum": ["net", "gross"]}, discount=num,
                        valid_days={"type": "integer"}, notes={"type": "string"},
                        lang={"type": "string", "enum": ["bg", "en"]}, show_bgn={"type": "boolean"}),
                 make_offer, describe=lambda a: f"Make an offer for {a.get('customer') or 'a customer'}"))
