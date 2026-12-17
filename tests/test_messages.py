"""WhatsApp and calls, with the Windows parts swapped for fakes."""

from __future__ import annotations

import pytest

from jarvis import contacts as C
from jarvis.tools import ToolContext, build_registry
from jarvis.tools import messages as MS
from jarvis.tools.registry import Risk


@pytest.fixture
def pc(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg={}, is_windows=True)
    log = {"opened": [], "enter": 0, "front": "WhatsApp"}
    monkeypatch.setitem(MS.PLUMBING, "open", lambda uri: log["opened"].append(uri))
    monkeypatch.setitem(MS.PLUMBING, "front", lambda: log["front"])
    monkeypatch.setitem(MS.PLUMBING, "activate", lambda t: True)
    monkeypatch.setitem(MS.PLUMBING, "enter", lambda: log.__setitem__("enter", log["enter"] + 1))
    monkeypatch.setitem(MS.PLUMBING, "sleep", lambda s: None)
    return ctx, log


def test_whatsapp_opens_the_chat_by_number_and_presses_enter(pc):
    ctx, log = pc
    out = MS.send_whatsapp(ctx, "0888 123 456", "Running 10 minutes late")
    assert log["opened"] == ["whatsapp://send?phone=359888123456&text=Running%2010%20minutes%20late"]
    assert log["enter"] == 1 and out.startswith("Sent to 0888 123 456 (+359888123456)")
    out = MS.send_whatsapp(ctx, "+359888123456", "draft only", send=False)
    assert log["enter"] == 1 and "press Enter" in out


def test_whatsapp_never_presses_enter_in_another_window(pc):
    ctx, log = pc
    log["front"] = "Notepad"
    out = MS.send_whatsapp(ctx, "0888123456", "hi")
    assert out.startswith("ERROR") and log["enter"] == 0


def test_names_need_a_saved_number_and_one_match(pc):
    ctx, log = pc
    assert "no phone number for Maria" in MS.send_whatsapp(ctx, "Maria", "hi")
    cb = C.book(ctx)
    cb.add("Maria Georgieva", phone="0877 111 222")
    cb.add("Maria Petrova", phone="0877 333 444")
    assert "More than one contact" in MS.send_whatsapp(ctx, "Maria", "hi")
    assert MS.send_whatsapp(ctx, "Maria Petrova", "hi").startswith("Sent to Maria Petrova (+359877333444)")
    assert log["opened"][-1].startswith("whatsapp://send?phone=359877333444&")


def test_asks_only_for_numbers_he_did_not_give(pc):
    ctx, _ = pc
    reg = build_registry({"tools": {"enabled": ["messages"]}})
    tool = reg.get("send_whatsapp")
    C.book(ctx).add("Petar", phone="0888 123 456")
    ctx.request = "write Petar on whatsapp that the order is here"
    assert tool.risk_for({"to": "Petar", "text": "x"}, ctx) == Risk.SAFE
    assert tool.risk_for({"to": "+359 888 999 000", "text": "x"}, ctx) == Risk.CONFIRM
    ctx.request = "message 0888 999 000: the order is here"
    assert tool.risk_for({"to": "+359888999000", "text": "x"}, ctx) == Risk.SAFE
    assert reg.get("phone_call").risk_for({"to": "+359888999000"}, ctx) == Risk.SAFE


def test_calls_go_to_the_tel_handler(pc):
    ctx, log = pc
    assert MS.phone_call(ctx, "0888 123 456").startswith("Calling 0888 123 456 (+359888123456)")
    assert log["opened"][-1] == "tel:+359888123456"
    ctx.is_windows = False
    assert MS.phone_call(ctx, "0888 123 456").startswith("ERROR")
