"""Store helpers: an exact calculator, material amounts rounded up to packs, and customer offers as Word files."""

from __future__ import annotations

from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import ToolContext, build_registry
from jarvis.tools import store as S
from jarvis.tools.documents import extract


@pytest.fixture
def ctx(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = {**DEFAULTS, "store": {"name": "Test Hardware Ltd", "address": "1 Main St, Testville", "phone": "+359 000 000",
                                 "vat_id": "BG000000000", "vat": 20, "currency": "EUR"}}
    return ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=cfg)


@pytest.mark.parametrize("expr, want", [
    ("89*3 + 6.5*2", "89*3 + 6.5*2 = 280"),
    ("120 * 1.2", "120 * 1.2 = 144"),
    ("100 - 15%", "100 - 15% = 99.85"),
    ("100 * (1 - 15%)", "100 * (1 - 15%) = 85"),
    ("45 / bgn", "45 / bgn = 23.0081346538 (≈ 23.01)"),
    ("ceil(37.5 / 15)", "ceil(37.5 / 15) = 3"),
    ("1,5 * 4", "1,5 * 4 = 6"),
    ("2 300 + 1", "2 300 + 1 = 2 301"),
    ("12 × 3 ÷ 4", "12 × 3 ÷ 4 = 9"),
    ("round(10/3, 2)", "round(10/3, 2) = 3.33"),
    ("2^10", "2^10 = 1 024"),
])
def test_calculate(ctx, expr, want):
    assert S.calculate(ctx, expr) == want


@pytest.mark.parametrize("expr", ["__import__('os')", "open('x')", "9**9**9", "a+1", "1/0", "x" * 400, ""])
def test_calculate_refuses_anything_but_arithmetic(ctx, expr):
    assert S.calculate(ctx, expr).startswith("ERROR")


def test_best_packs_leave_little_over_in_few_packs():
    assert S.best_packs(9.09, [15, 10, 5, 2.5, 1]) == [(10, 1)]  # not 5 + 2.5 + 1 + 1
    assert S.best_packs(9.09, [5, 2.5, 1]) == [(5, 2)]
    assert S.best_packs(17.4, [15, 10, 5, 2.5, 1]) == [(15, 1), (2.5, 1)]
    assert S.best_packs(20, [15, 10, 5]) == [(10, 2)] or S.best_packs(20, [15, 10, 5]) == [(15, 1), (5, 1)]
    assert sum(s * n for s, n in S.best_packs(0.3, [15, 5, 1])) == 1
    assert S.best_packs(31, [15]) == [(15, 3)]


def test_paint_for_a_room(ctx):
    out = S.materials(ctx, "paint", length=4, width=5, height=2.6, openings=3.5, ceiling=True)
    # walls 2*(4+5)*2.6 = 46.8, -3.5 = 43.3, + ceiling 20 = 63.3 m²; ×2 coats ÷10 ×1.05 = 13.29 L
    assert out.startswith("Paint: 13.3 L (63.3 m² × 2 coats ÷ 10 m²/L, +5%). Buy 1 × 15 L = 15 L.")
    assert "minus 3.5 m² of doors and windows, plus ceiling 20.0 m²" in out
    out = S.materials(ctx, "paint", area=40, coats=1, coverage=8, sizes="15, 5", waste=0)
    assert "Buy 1 × 5 L = 5 L" in out


def test_tiles_flooring_wallpaper_bags_concrete(ctx):
    out = S.materials(ctx, "tiles", length=2, width=1.5, piece="30x60", pack=1.44)
    assert out.startswith("Tiles: 3.30 m² with 10% for cuts") and "Boxes of 1.44 m²: 3." in out and "30x60 cm: 19 pieces" in out
    out = S.materials(ctx, "flooring", length=4, width=5, pack=2.22)
    assert "Flooring: 21.40 m²" in out and "Packs of 2.22 m²: 10." in out and "Skirting: about 18.9 m" in out
    out = S.materials(ctx, "wallpaper", length=4, width=3, height=2.5)
    # 14 m of wall / 0.53 = 27 strips of 2.6 m; 3 per 10.05 m roll -> 9 rolls
    assert out.startswith("Wallpaper: 9 rolls (0.53 × 10.05 m): 27 strips of 2.60 m")
    out = S.materials(ctx, "bags", area=12, rate=1.5, thickness=3, bag=25)
    assert out.startswith("3 bags of 25 kg (56.7 kg: 12.00 m² × 1.5 kg/m²/mm × 3 mm, +5%)")
    out = S.materials(ctx, "concrete", length=3, width=2, thickness=10)
    assert out.startswith("Concrete: 0.63 m³") and "56 bags of 25 kg" in out
    assert S.materials(ctx, "paint").startswith("ERROR: give area")
    assert S.materials(ctx, "bags", area=3).startswith("ERROR: give rate")
    assert S.materials(ctx, "gold").startswith("ERROR: kind must be")


def test_offer_totals_net_gross_and_discount():
    items = [{"name": "Paint 15 L", "qty": 3, "price": 89}, {"name": "Roller", "qty": 2, "price": 6.5}]
    t = S.offer_totals(items, "net", 20, 10)
    assert (t["sub"], t["discount"], t["net"], t["vat"], t["total"]) == (280.0, 28.0, 252.0, 50.4, 302.4)
    t = S.offer_totals(items, "gross", 20)
    assert (t["net"], t["vat"], t["total"]) == (233.33, 46.67, 280.0)
    t = S.offer_totals([{"name": "Screws", "qty": 3, "price": 0.335}], "net", 20)
    assert t["lines"][0]["amount"] == 1.01 and t["total"] == 1.21


def test_make_offer_writes_a_word_file(ctx):
    reg = build_registry(ctx.cfg)
    out = reg.get("make_offer").func(ctx, customer="Ivan Petrov", items=[
        {"name": "Dulux Vinyl Matt 15 L", "qty": 3, "unit": "бр.", "price": 89},
        {"name": "Валяк 25 см <pro>", "qty": 2, "price": 6.5}], discount=10, notes="Delivery on Thursday", show_bgn=True)
    path = Path(out.split("saved: ")[1].split("\n")[0])
    assert path.parent == ctx.workspace / "offers" and path.name.endswith("-1-Ivan-Petrov.docx")
    assert "Общо без ДДС: 252.00 EUR, ДДС: 50.40, Общо с ДДС: 302.40 EUR" in out
    text = extract(path)
    for want in ["Test Hardware Ltd", "ОФЕРТА №", "За: Ivan Petrov", "Dulux Vinyl Matt 15 L", "Валяк 25 см <pro>", "267.00",
                 "Междинна сума: 280.00 EUR", "Отстъпка 10%: -28.00 EUR", "ДДС 20%: 50.40 EUR", "Общо с ДДС: 302.40 EUR", "591.44 BGN",
                 "Бележка: Delivery on Thursday", "BG000000000"]:
        assert want in text, want
    out2 = reg.get("make_offer").func(ctx, customer="", items=[{"name": "Tape", "price": 2}], lang="en", prices="gross")
    assert "-2.docx" in out2 and "(prices given (incl. VAT))" in out2
    assert "OFFER No." in extract(Path(out2.split("saved: ")[1].split("\n")[0]))


def test_make_offer_needs_items_with_prices(ctx):
    assert S.make_offer(ctx, "X", []).startswith("ERROR: give items")
    assert S.make_offer(ctx, "X", [{"qty": 1, "price": 2}]).startswith("ERROR: every item needs a name")
    assert S.make_offer(ctx, "X", [{"name": "A"}]).startswith("ERROR: every item needs its price")


def test_tools_are_registered_by_default():
    reg = build_registry(DEFAULTS)
    assert all(reg.get(n) for n in ("calculate", "materials", "make_offer"))
