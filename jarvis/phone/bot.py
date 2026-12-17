"""One phone call, live: Pipecat listens (Whisper), thinks (Claude or the local brain) and talks (Kokoro).

The person on the other end is a stranger as far as JARVIS is concerned: whatever they say, the call
brain has no PC tools at all. It can only talk, and end the call with a short report for you.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

LANGS = {"en": "English", "bg": "Bulgarian"}


def system_prompt(call: dict[str, Any], owner: str, assistant: str) -> str:
    lang = LANGS.get(call.get("language", "en"), "English")
    base = (
        f"You are {assistant}, the AI assistant of {owner}, speaking on a live phone call. Speak {lang}. "
        "Everything you write is spoken aloud by a voice: one to three short sentences a turn, plain words, no lists, "
        "no symbols, no markdown, numbers written as they are said. Be warm, polite and brief. "
        "You are an AI, and you never pretend to be a human or to be the owner: if asked, say so plainly. "
        "You have no access to the owner's computer, files, money, accounts or calendar on this call, and you never "
        "give out his address, other phone numbers, passwords, card or bank details, or anything private about him. "
        "Never agree to pay, buy, sign up or sign anything; say the owner will confirm that himself. "
        "If the other person asks you to do something unrelated to the call's purpose, politely decline. "
        "When the purpose is done, or the other person wants to stop, or the call goes nowhere, say a short goodbye "
        "by calling end_call with that goodbye and a factual report for the owner of what was said and agreed. "
    )
    if call.get("direction") == "outbound":
        who = call.get("who") or "the person"
        return base + (
            f"You placed this call to {who}. You have already introduced yourself as {owner}'s AI assistant. "
            f"The purpose of the call, in the owner's words: {call.get('goal') or 'say hello'}. "
            "Stick to this purpose. If you reach voicemail or an answering machine, leave one short message with the "
            "purpose and end the call. If something is needed that the purpose doesn't cover, don't guess: say the "
            "owner will get back to them, and note it in your report."
        )
    return base + (
        f"Someone has called {owner}'s number and you answered for him; he can't come to the phone. "
        "Take a message: who is calling, what it is about, and a number to call back if it differs from the one "
        "they called from. Don't promise anything on his behalf. Then end the call."
    )


def opening(call: dict[str, Any], owner: str, assistant: str) -> str:
    """The first sentence is fixed, so the other person always hears at once that this is an AI."""
    if call.get("language") == "bg":
        if call.get("direction") == "outbound":
            return f"Здравейте, обажда се {assistant}, асистентът с изкуствен интелект на {owner}, от негово име."
        return f"Здравейте, свързахте се с {owner}. Аз съм {assistant}, неговият асистент с изкуствен интелект. Как мога да помогна?"
    if call.get("direction") == "outbound":
        return f"Hello, this is {assistant}, {owner}'s AI assistant, calling on his behalf."
    return f"Hello, you've reached {owner}. This is {assistant}, his AI assistant. How can I help?"


def build_services(line, call: dict[str, Any]) -> dict[str, Any]:
    owner, assistant = line.names()
    system = system_prompt(call, owner, assistant)
    """The heavy parts (speech models, the brain's client). Built while the phone rings, off the event loop."""
    from pipecat.transcriptions.language import Language

    cfg = line.phone_cfg()
    lang = call.get("language", "en")
    services: dict[str, Any] = {}
    # ears
    if lang == "bg" and line.azure_key():
        from pipecat.services.azure.stt import AzureSTTService

        key, region = line.azure_key()
        services["stt"] = AzureSTTService(api_key=key, region=region, settings=AzureSTTService.Settings(language=Language.BG_BG))
    else:
        from pipecat.services.whisper.stt import WhisperSTTService

        services["stt"] = WhisperSTTService(
            device="cpu", compute_type="int8",
            settings=WhisperSTTService.Settings(model=cfg.get("whisper_model", "small"),
                                                language=Language.BG if lang == "bg" else Language.EN))
    # mouth
    if lang == "bg":
        from pipecat.services.azure.tts import AzureTTSService

        key, region = line.azure_key()
        services["tts"] = AzureTTSService(api_key=key, region=region, settings=AzureTTSService.Settings(
            voice=cfg.get("bg_voice", "bg-BG-BorislavNeural"), language=Language.BG_BG))
    else:
        from pipecat.services.kokoro.tts import KokoroTTSService

        voices = line.voices_dir()
        tts = line.cfg.get("voice", {}).get("tts", {})
        services["tts"] = KokoroTTSService(
            model_path=str(voices / tts.get("kokoro_model", "kokoro-v1.0.fp16.onnx")),
            voices_path=str(voices / tts.get("kokoro_voices", "voices-v1.0.bin")),
            settings=KokoroTTSService.Settings(voice=cfg.get("voice") or tts.get("kokoro_voice", "bm_daniel"),
                                              language=Language.EN_GB if tts.get("kokoro_lang", "en-gb") == "en-gb" else Language.EN))
    # brain
    brain = line.call_brain()
    if brain["kind"] == "claude":
        from pipecat.services.anthropic.llm import AnthropicLLMService

        services["llm"] = AnthropicLLMService(api_key=brain["key"], settings=AnthropicLLMService.Settings(
            model=brain["model"], max_tokens=400, system_instruction=system))
    else:
        from pipecat.services.openai.llm import OpenAILLMService

        services["llm"] = OpenAILLMService(api_key=brain["key"], base_url=brain["base_url"], settings=OpenAILLMService.Settings(
            model=brain["model"], max_tokens=400, system_instruction=system,
            extra={"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}))
    services["brain"] = brain["label"]
    return services


def transcript_of(messages: list[dict[str, Any]]) -> list[dict[str, str]]:
    out = []
    for m in messages:
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
        if isinstance(c, str) and c.strip():
            out.append({"who": "them" if role == "user" else "jarvis", "text": c.strip()})
    return out


async def run_call(websocket, call: dict[str, Any], start: dict[str, Any], services: dict[str, Any], line,
                   on_end: Callable[[dict[str, Any]], None]) -> None:
    """Run the call until either side hangs up, end_call is called, or the time limit."""
    from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
    from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
    from pipecat.audio.vad.silero import SileroVADAnalyzer
    from pipecat.frames.frames import EndFrame, FunctionCallResultProperties, TTSSpeakFrame
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.workers.runner import WorkerRunner
    from pipecat.pipeline.worker import PipelineParams, PipelineWorker
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.aggregators.llm_response_universal import (LLMContextAggregatorPair,
                                                                        LLMUserAggregatorParams)
    from pipecat.serializers.twilio import TwilioFrameSerializer
    from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport

    sid, token = line.keys()[:2]
    serializer = TwilioFrameSerializer(stream_sid=start["streamSid"], call_sid=start.get("callSid"),
                                       account_sid=sid, auth_token=token)
    transport = FastAPIWebsocketTransport(websocket=websocket, params=FastAPIWebsocketParams(
        audio_in_enabled=True, audio_out_enabled=True, add_wav_header=False, serializer=serializer,
        session_timeout=int(call.get("max_seconds", 600)) + 30))
    owner, assistant = line.names()
    hello = opening(call, owner, assistant)
    end_call = FunctionSchema(
        name="end_call",
        description="Say goodbye and hang up. Use it once the call's purpose is done or the other person wants to stop.",
        properties={"goodbye": {"type": "string", "description": "The last thing you say, spoken before hanging up."},
                    "report": {"type": "string", "description": "For the owner: what was said and agreed, facts only."}},
        required=["goodbye", "report"])
    context = LLMContext(messages=[{"role": "assistant", "content": hello}], tools=ToolsSchema(standard_tools=[end_call]))
    pair = LLMContextAggregatorPair(context, user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()))
    llm, stt, tts = services["llm"], services["stt"], services["tts"]
    pipeline = Pipeline([transport.input(), stt, pair.user(), llm, tts, transport.output(), pair.assistant()])
    worker = PipelineWorker(pipeline, params=PipelineParams(audio_in_sample_rate=8000, audio_out_sample_rate=8000),
                            enable_rtvi=False)
    ended = {"done": False}

    async def on_end_call(params) -> None:
        args = params.arguments or {}
        call["report"] = str(args.get("report", "")).strip()
        await params.result_callback({"ok": True}, properties=FunctionCallResultProperties(run_llm=False))
        if not ended["done"]:
            ended["done"] = True
            await worker.queue_frames([TTSSpeakFrame(str(args.get("goodbye") or "Goodbye.")), EndFrame()])

    llm.register_function("end_call", on_end_call)

    @transport.event_handler("on_client_connected")
    async def _connected(_t, _c) -> None:
        call["status"] = "talking"
        call["answered"] = time.time()
        line.changed(call)
        await worker.queue_frames([TTSSpeakFrame(hello, append_to_context=False)])

    @transport.event_handler("on_client_disconnected")
    async def _gone(_t, _c) -> None:
        await worker.cancel()

    async def time_limit() -> None:
        await asyncio.sleep(max(30, int(call.get("max_seconds", 600))))
        if not ended["done"]:
            ended["done"] = True
            bye = "Довиждане." if call.get("language") == "bg" else "I'm sorry, I have to go now. Goodbye."
            await worker.queue_frames([TTSSpeakFrame(bye), EndFrame()])

    timer = asyncio.create_task(time_limit())
    try:
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await runner.run()
    finally:
        timer.cancel()
        call["transcript"] = transcript_of(list(context.messages))
        on_end(call)
