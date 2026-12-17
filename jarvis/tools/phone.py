"""JARVIS's own phone line (jarvis/phone): he places real calls and talks himself, and can answer calls.

- ai_call: JARVIS rings a number through your Twilio number and handles the conversation for a purpose
  you give ("ring the dentist and move my appointment to Friday"). It returns at once; when the call
  ends you get his report in the chat, aloud and as a notification.
- phone_line: the line's state, answering on/off, or close it.
- call_log: recent calls with their reports and transcripts.

The older phone_call (tools/messages.py) still rings a number through Phone Link for YOU to talk.

Who JARVIS may call without asking: a number in your own words, or a contact you named, in a request
that asks for a call. Anyone else, or a call you didn't ask for, is shown to you first.
"""

from __future__ import annotations

import re

from .registry import Registry, Risk, Tool, ToolContext, params

CALL_WORDS = re.compile(r"\b(call|calls|calling|ring|phone|dial|обади|обадиш|обаждане|звънни|звънне|звъннеш|позвъни|набери)", re.I)
ANSWER_WORDS = re.compile(r"\b(answer|answering|pick up|вдигай|вдига|отговаряй|отговаря)", re.I)


def _line(ctx: ToolContext):
    from .. import phone

    return phone.line_for(ctx.data_dir, ctx.cfg)


def _call_risk(args: dict, ctx: ToolContext) -> Risk:
    from .messages import _book, number_for

    req = getattr(ctx, "request", "") or ""
    try:
        number, _ = number_for(ctx, str(args.get("to", "")))
    except ValueError:
        return Risk.SAFE  # nothing happens: the tool says it has no number
    return Risk.SAFE if CALL_WORDS.search(req) and _book(ctx).phone_ok(number, req) else Risk.CONFIRM


def ai_call(ctx: ToolContext, to: str, purpose: str, language: str = "") -> str:
    from .. import phone
    from .messages import number_for

    if not str(purpose).strip():
        return "ERROR: say what the call is for, so JARVIS knows what to talk about."
    try:
        number, who = number_for(ctx, to)
    except ValueError as e:
        return f"ERROR: {e}"
    if not number.startswith("+"):
        return "ERROR: give the number with its country code (+359...), or a contact's name."
    lang = str(language or "").lower()[:2]
    try:
        call = _line(ctx).place(number, who, str(purpose).strip(), lang if lang in ("en", "bg") else "")
    except phone.PhoneError as e:
        return f"ERROR: {e}"
    return (f"Ringing {who} ({number}) now. JARVIS opens by saying he's your AI assistant, talks about: "
            f"{purpose.strip()[:200]}. You'll get his report here when the call ends "
            f"(at most {call['max_seconds'] // 60} minutes).")


def _line_risk(args: dict, ctx: ToolContext) -> Risk:
    if args.get("action") == "answer_on" and not ANSWER_WORDS.search(getattr(ctx, "request", "") or ""):
        return Risk.CONFIRM
    return Risk.SAFE


def phone_line(ctx: ToolContext, action: str = "status") -> str:
    from .. import phone

    line = _line(ctx)
    try:
        if action == "answer_on":
            return line.set_answering(True)
        if action == "answer_off":
            return line.set_answering(False)
        if action == "stop":
            if line.busy():
                return "ERROR: a call is going on; the line closes when it ends."
            line.stop()
            return "The phone line is closed. It opens again by itself for the next call."
    except phone.PhoneError as e:
        return f"ERROR: {e}"
    s = line.status()
    if s["installed"]:
        return "The phone line can't work yet: " + s["installed"]
    if not s["configured"]:
        return "The phone line isn't connected: add the Twilio keys on Apps > Phone line (your step)."
    live = "; ".join(f"{c['direction']} {c.get('who', '')} ({c['status']})" for c in s["live"]) or "no call now"
    return (f"Number {s['number']}. Line {'open' if s['up'] else 'closed (opens for each call)'}. Answering "
            f"{'ON' if s['answering'] else 'off'}. Call brain: {s['brain']}. {live}.")


def call_log(ctx: ToolContext, limit: int = 5, transcript: bool = False) -> str:
    from .. import phone

    calls = _line(ctx).history(max(1, min(20, int(limit or 5))))
    if not calls:
        return "No calls yet."
    out = []
    for c in calls:
        out.append(f"{c['id']}: {phone.report_text(c)}")
        if transcript:
            for t in c.get("transcript") or []:
                out.append(f"   {'Them' if t['who'] == 'them' else 'JARVIS'}: {t['text']}")
    return "\n".join(out)


def register(reg: Registry) -> None:
    reg.add(Tool(
        "ai_call",
        "JARVIS himself phones someone through the user's Twilio number and talks to them, for a purpose the user "
        "gave (book, ask, confirm, pass on a message). to: a number or a contact's name. purpose: what to achieve, "
        "with every detail the other side may need. language: en or bg (default from the Phone line screen). "
        "Returns at once; the report comes when the call ends. Use phone_call instead when the user wants to "
        "talk himself.",
        params(["to", "purpose"], to={"type": "string"}, purpose={"type": "string"},
               language={"type": "string", "enum": ["en", "bg"]}),
        ai_call, risk_fn=_call_risk,
        describe=lambda a: f"JARVIS phones {a.get('to', '')} about: {str(a.get('purpose', ''))[:120]}"))
    reg.add(Tool(
        "phone_line",
        "JARVIS's phone line: status, answer_on (JARVIS answers calls to the Twilio number and takes messages), "
        "answer_off, or stop (close the line).",
        params([], action={"type": "string", "enum": ["status", "answer_on", "answer_off", "stop"]}),
        phone_line, risk_fn=_line_risk, describe=lambda a: f"Phone line: {a.get('action', 'status')}"))
    reg.add(Tool(
        "call_log",
        "Recent phone calls JARVIS made or answered, with his report of each; transcript=true adds what was said.",
        params([], limit={"type": "integer"}, transcript={"type": "boolean"}),
        call_log))
