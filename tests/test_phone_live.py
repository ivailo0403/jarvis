"""A whole phone call, end to end, on this machine: a fake Twilio streams real speech (made with Kokoro)
into JARVIS's phone line; real Silero VAD finds the turns; a fake brain (an OpenAI-style server) answers
and then hangs up with end_call; Kokoro speaks the answers back as 8 kHz mu-law, like a real call.

Only the speech-to-text is faked (Whisper's model can't be downloaded everywhere). Needs the phone parts
(requirements-phone.txt) and the Kokoro files: set JARVIS_TEST_VOICES to the folder that holds them.
"""

import asyncio
import base64
import json
import os
import socket
import threading
import time
from pathlib import Path

import pytest

VOICES = Path(os.environ.get("JARVIS_TEST_VOICES", "voices"))
pytest.importorskip("pipecat")
pytest.importorskip("uvicorn")
if not (VOICES / "kokoro-v1.0.fp16.onnx").is_file():
    pytest.skip("Kokoro files not found (JARVIS_TEST_VOICES)", allow_module_level=True)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ---- a fake OpenAI-style brain: answers once, then ends the call ------------------------------------
def fake_brain(port: int, seen: list):
    import uvicorn
    from fastapi import FastAPI, Request
    from fastapi.responses import StreamingResponse

    app = FastAPI()

    def chunk(delta: dict, finish=None) -> str:
        return "data: " + json.dumps({"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "jarvis",
                                      "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"

    @app.post("/v1/chat/completions")
    async def chat(req: Request):
        body = await req.json()
        seen.append(body)
        users = [m for m in body["messages"] if m["role"] == "user"]

        def gen():
            if len(users) < 2:
                yield chunk({"role": "assistant", "content": "I'd like to book a table for two "})
                yield chunk({"content": "at eight tonight, please."})
                yield chunk({}, "stop")
            else:
                args = json.dumps({"goodbye": "Thank you, goodbye.", "report": "Table for two booked at 8 pm."})
                yield chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                                                  "function": {"name": "end_call", "arguments": ""}}]})
                yield chunk({"tool_calls": [{"index": 0, "function": {"arguments": args}}]})
                yield chunk({}, "tool_calls")
            yield "data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return server


class FakeTwilio:
    calls: list = []

    def __init__(self, sid, token):
        pass

    def account(self):
        return {"type": "Trial"}

    def number_sid(self, n):
        return "PN1"

    def number_kind(self, n):
        return "twilio"

    def call(self, to, from_, twiml, limit):
        FakeTwilio.calls.append({"to": to, "from": from_, "twiml": twiml, "limit": limit})
        return {"sid": "CA123"}

    def set_voice_url(self, number, url):
        pass


class FakeTunnel:
    url = "https://test-line.trycloudflare.com"

    def up(self):
        return True

    def stop(self):
        pass


def test_a_whole_call(tmp_path, monkeypatch):
    import numpy as np
    from kokoro_onnx import Kokoro
    from pipecat.audio.g711 import pcm_to_ulaw
    from pipecat.frames.frames import TranscriptionFrame
    from pipecat.services.stt_service import SegmentedSTTService
    from pipecat.utils.time import time_now_iso8601

    from jarvis import phone

    brain_port, line_port = free_port(), free_port()
    seen: list = []
    fake_brain(brain_port, seen)
    heard = iter(["Hello, Luna restaurant.", "Sure, that's booked for you."])

    class FakeEars(SegmentedSTTService):
        async def run_stt(self, audio: bytes):
            yield TranscriptionFrame(next(heard, "Okay."), "caller", time_now_iso8601())

    import pipecat.services.whisper.stt as whisper

    class FakeWhisper(FakeEars):
        Settings = whisper.WhisperSTTService.Settings

        def __init__(self, device=None, compute_type=None, settings=None):
            super().__init__()

    monkeypatch.setattr(whisper, "WhisperSTTService", FakeWhisper)
    data = tmp_path / "data"
    data.mkdir()
    (data / "phone.key").write_text(json.dumps({"account_sid": "AC" + "1" * 32, "auth_token": "t" * 32, "number": "+15550001111"}))
    cfg = {"user": {"name": "Ivaylo"}, "phone": {"port": line_port, "brain": "local"},
           "voice": {"tts": {"voices_dir": str(VOICES)}},
           "brain": {"local": {"backend": "openai", "base_url": f"http://127.0.0.1:{brain_port}/v1", "model": "jarvis",
                               "api_key": "none"}}}
    line = phone.Line(data, cfg)
    line.save_settings(brain="local")
    line.client_factory = FakeTwilio
    monkeypatch.setattr(phone, "installed", lambda: "")
    line._start_server()
    line.tunnel = FakeTunnel()
    events = []
    line.listeners.append(events.append)

    out = line.place("+359888123456", "Luna restaurant", "Book a table for two at 8 pm tonight.")
    assert out["status"] == "ringing" and FakeTwilio.calls[-1]["to"] == "+359888123456"
    twiml = FakeTwilio.calls[-1]["twiml"]
    assert 'url="wss://test-line.trycloudflare.com/twilio/stream"' in twiml
    token = twiml.split('name="token" value="')[1].split('"')[0]

    kokoro = Kokoro(str(VOICES / "kokoro-v1.0.fp16.onnx"), str(VOICES / "voices-v1.0.bin"))

    async def speech(text: str) -> bytes:
        audio, rate = kokoro.create(text, voice="af_heart", lang="en-us")
        pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
        from pipecat.audio.utils import create_file_resampler

        return pcm_to_ulaw(await create_file_resampler().resample(pcm, rate, 8000))

    async def caller() -> dict:
        import websockets

        got = {"media": 0, "events": []}
        silence = b"\xff" * 160
        lines = [await speech("Hello, Luna restaurant."), await speech("Sure, that's booked for you.")]
        async with websockets.connect(f"ws://127.0.0.1:{line_port}/twilio/stream") as ws:
            await ws.send(json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"}))
            await ws.send(json.dumps({"event": "start", "start": {"streamSid": "MZ1", "callSid": "CA123",
                                      "customParameters": {"token": token},
                                      "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1}}}))

            async def reader():
                async for m in ws:
                    msg = json.loads(m)
                    got["events"].append(msg.get("event"))
                    if msg.get("event") == "media":
                        got["media"] += 1

            r = asyncio.create_task(reader())

            async def say(audio: bytes, then_quiet: float):
                for i in range(0, len(audio), 160):
                    await ws.send(json.dumps({"event": "media", "streamSid": "MZ1",
                                              "media": {"payload": base64.b64encode(audio[i:i + 160]).decode()}}))
                    await asyncio.sleep(0.02)
                for _ in range(int(then_quiet / 0.02)):
                    await ws.send(json.dumps({"event": "media", "streamSid": "MZ1",
                                              "media": {"payload": base64.b64encode(silence).decode()}}))
                    await asyncio.sleep(0.02)

            try:
                await say(b"", 3.0)  # they listen to JARVIS's opening
                await say(lines[0], 6.0)  # they answer; JARVIS asks for the table
                await say(lines[1], 8.0)  # they confirm; JARVIS says goodbye and hangs up
            except websockets.ConnectionClosed:
                got["closed_by_jarvis"] = True
            try:
                await asyncio.wait_for(r, 20)
            except (asyncio.TimeoutError, Exception):
                r.cancel()
        return got

    got = asyncio.run(caller())
    for _ in range(100):
        if any(e["done"] for e in events):
            break
        time.sleep(0.1)
    line.stop()
    done = [e for e in events if e["done"]][-1]
    call = done["call"]
    assert got.get("closed_by_jarvis"), got  # JARVIS hung up himself
    assert got["media"] > 50, got  # JARVIS spoke (opening, the request, the goodbye)
    assert call["status"] == "done", call
    assert call["report"] == "Table for two booked at 8 pm."
    said = [t["text"] for t in call["transcript"]]
    assert said[0].startswith("Hello, this is JARVIS, Ivaylo's AI assistant")
    assert any("table for two" in s for s in said)
    assert "Table for two booked at 8 pm." in done["text"]
    # the brain was told the purpose, and that it is an AI with no access to anything
    system = seen[0]["messages"][0]["content"]
    assert "Book a table for two at 8 pm tonight." in system and "never pretend to be a human" in system
    assert [t["function"]["name"] for t in seen[0]["tools"]] == ["end_call"]
    assert (data / "calls" / f"{call['id']}.json").is_file()
