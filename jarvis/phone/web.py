"""The phone line's small web server (FastAPI on 127.0.0.1), reached by Twilio through the tunnel.

Two doors, both locked:
- POST /twilio/voice  Twilio asks what to do with a call to your number. Refused unless the request
                      carries Twilio's signature made with your Auth Token.
- WS   /twilio/stream The call's audio. Refused unless its first message carries a one-time token
                      that JARVIS itself handed to Twilio for this very call, a moment ago.
Everything else answers 404.

(fastapi is imported at the top on purpose: with postponed annotations, FastAPI finds the
Request and WebSocket types by name in this module.)
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import Response

from . import twilio

log = logging.getLogger("jarvis.phone")


def make_app(line):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def xml(body: str, code: int = 200) -> Response:
        return Response(content='<?xml version="1.0" encoding="UTF-8"?>' + body, status_code=code, media_type="text/xml")

    @app.post("/twilio/voice")
    async def voice(request: Request) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items()}
        url = line.public_url() + "/twilio/voice"
        if not twilio.valid(line.auth_token(), url, form, request.headers.get("x-twilio-signature", "")):
            log.warning("phone: refused a webhook without a valid Twilio signature")
            return Response(status_code=403)
        token = await asyncio.to_thread(line.incoming, form)
        if not token:
            return xml(twilio.reject_twiml())
        return xml(twilio.stream_twiml(line.ws_url(), token))

    @app.websocket("/twilio/stream")
    async def stream(ws: WebSocket) -> None:
        await ws.accept()
        start: dict[str, Any] | None = None
        try:
            for _ in range(5):  # "connected", then "start" with the call's details
                msg = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
                if msg.get("event") == "start":
                    start = msg.get("start") or {}
                    break
        except Exception:
            start = None
        token = str(((start or {}).get("customParameters") or {}).get("token", ""))
        call = line.claim(token) if start else None
        if not call:
            log.warning("phone: refused an audio stream without a valid call token")
            await ws.close(code=1008)
            return
        await line.run(ws, call, start)

    return app
