# Phone line: JARVIS makes and answers real calls

JARVIS gets his own phone number (Twilio) and talks on calls himself, live, with
[Pipecat](https://github.com/pipecat-ai/pipecat). Open it at **Apps > Phone line**, or just ask:
"call Luna restaurant and book a table for two at 8".

The older **phone_call** (Apps > WhatsApp and calls) still rings a number through Phone Link for
*you* to talk. **ai_call** is JARVIS talking.

## How a call flows

```
you: "call the dentist..."  ->  ai_call  ->  Twilio REST: ring +359..., TwiML <Connect><Stream>
                                               |
the other phone  <== PSTN ==>  Twilio  <== WebSocket (8 kHz mu-law) ==>  Cloudflare tunnel
                                                                              |
                                  127.0.0.1:8770 (FastAPI)  ->  Pipecat pipeline:
                                  Silero VAD -> Whisper (ears) -> Claude / local brain -> Kokoro (voice)
```

- The line (web server + `cloudflared` quick tunnel, no account) starts for a call and closes 5 minutes
  after the last one, unless answering is on. The tunnel's address changes each start; JARVIS tells
  Twilio the new one.
- The speech models load while the phone rings, so the first words come quickly.
- The call brain is Claude Haiku 5.5 when JARVIS has a Claude key (quick on a live call), else the
  local brain. Change it under Settings on the screen.
- When the call ends, JARVIS's report comes to the Assistant page, aloud and as a notification.
  Transcripts are in `data/calls/` (text only, no audio is recorded). `call_log` reads them.

## Safety

- **Calls go out on his word only**: a number in his own message, or a contact he named, in a request
  that asks for a call (call, ring, обади се, звънни...). Anything else asks first.
- **Answering is off** until switched on. Then JARVIS answers calls to the Twilio number and takes a
  message; turning it off clears the number's webhook at Twilio.
- **Locked doors**: `/twilio/voice` refuses any request without Twilio's signature (HMAC with the
  Auth Token). `/twilio/stream` refuses any audio stream without the one-time token JARVIS gave Twilio
  for that very call (expires in 150 s, used once). Nothing else is served.
- **The call brain has no PC tools**: only `end_call`. It must say it is an AI in the first sentence (that
  sentence is fixed, not generated), never pretend to be human, never give out private details, never
  agree to pay or sign anything.
- **Time limit** per call (10 minutes by default) and **one call at a time**.
- Keys stay in `data/phone.key` (and `data/azure-speech.key`), never sent to the page.

## Install (on the PC)

```
powershell -ExecutionPolicy Bypass -File scripts\install_phone.ps1
```

Installs `requirements-phone.txt` into `.venv` and `cloudflared.exe` into `tools\cloudflared`
(its Authenticode signature must be Cloudflare's). Pipecat's own `[anthropic]` extra is left out
on purpose: it pins `anthropic<2`, and JARVIS needs 2.22+ (Pipecat works with it).

## His steps (accounts only)

1. Twilio account (done 17 Dec). A **trial** account can only ring numbers verified in the Twilio
   Console (his own mobile is, from sign-up), and Twilio plays a short trial notice first; after it,
   press a key on the phone to hear JARVIS. Adding credit (about $20) lifts both.
2. A number: Console > Phone Numbers > Buy a number (the trial gives one US number free).
   A Bulgarian number needs Twilio's regulatory approval: ID plus an address document dated within
   3 months, local to the number's area.
3. Apps > Phone line: paste the Account SID, Auth Token and the number. JARVIS checks them with Twilio.
4. Optional, for calls in Bulgarian: an Azure Speech resource (free tier), its key and region under
   "Bulgarian voice". Kokoro has no Bulgarian voice.

## Prices (Twilio, December 2026)

US number about $1.15 a month; Bulgarian local number $3 a month. Media Streams $0.0044 a minute.
Calls to Bulgarian mobiles: $0.21 a minute from an EEA (Bulgarian) number, $0.59 from a US number.
Landlines are far cheaper ($0.03 from EEA). Claude Haiku on a call costs about a cent a minute.

## Tests

`tests/test_phone.py` (fakes for Twilio and the tunnel) and `tests/test_phone_live.py`: a whole call on
this machine, with real Kokoro speech streamed in as a fake Twilio, real Silero turn-taking, a fake
OpenAI-style brain that hangs up with `end_call`. Run it with `JARVIS_TEST_VOICES=<folder with the
Kokoro files>`.
