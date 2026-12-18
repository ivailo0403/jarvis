# Architecture

## One turn

1. **Input.** Text from the console, or audio → `voice/stt.py` (faster-whisper) → text.
2. **Recall.** `agent.py` asks memory for snippets relevant to the message
   (`memory.recall`) and puts them into the system prompt with the date,
   OS and workspace path.
3. **Think.** The brain gets the system prompt, recent history and the list of
   tools (JSON schemas). It answers with text, or with tool calls.
4. **Act.** Each tool call goes to `tools/guard.py`:
   hard-block check → risk check (SAFE runs, CONFIRM asks you) → run → log.
   The result goes back to the brain. Up to `tools.max_rounds` rounds.
   With `tools.safety: model_asks` or `model`, the ask (and with `model` the
   hard block too) goes to `Agent.judge` instead: one more brain call that is
   shown your words and the step and nothing the conversation has read, and
   answers GO, ASK or STOP. An unreadable answer is an ASK.
5. **Answer.** Final text is shown (and spoken by Piper if voice is on).
6. **Record.** Both sides of the turn go into the memory session. Every
   `memory.commit_every` messages (and on exit / `/new`), the session is
   committed and OpenViking extracts long-term memories.

## The three seams

These are interfaces so parts can be swapped without touching the rest:

| Seam | Interface | Today | Later |
|---|---|---|---|
| Brain | `brain/base.py: Brain.chat(messages, tools) -> BrainReply` | Ollama, llama.cpp, Claude, OpenRouter | auto-escalation (local tries, cloud takes over when stuck), a vision model for the screen |
| Memory | `memory/base.py: recall / record / remember / commit` | OpenViking, SQLite fallback | learned skills, resources (your documents indexed) |
| Tools | `tools/registry.py: Tool(name, schema, func, risk)` | files, apps, shell, control, system | browser automation, Agent OS, email/calendar, security lab |

## Message format

Internally every message is `{"role", "content", "tool_calls"?, "tool_call_id"?, "name"?}`
with `ToolCall(id, name, arguments)`. Each brain converts to its own wire
format (`to_ollama_messages`, `to_claude`). Tests cover both conversions.

## Risk decisions

A tool has a fixed `risk` or a `risk_fn(args, ctx)` that decides from the real
arguments, e.g. `write_file` is SAFE for a new file inside your folders and
CONFIRM for overwriting or anything outside. `never_auto=True` (shell,
delete) means config can't switch the question off.

## The dashboard

`python -m jarvis.dashboard` is the same agent behind a local web page instead of a console.

* `server.py` binds 127.0.0.1 first and opens the window; `bring_up()` then starts the helper
  servers, builds the agent and `attach()`es it, so the page can show the start-up.
* `core.py` owns the conversation. Every request runs on one worker thread (`jarvis-agent`):
  browser automation requires that the thread that opened the browser makes every later call.
  The guard's "may I?" becomes a question on the page; Stop makes the next tool call raise
  `Stopped`, and the cut-off turn is replaced in the history by a short well-formed record.
* Live updates go to the page as server-sent events (`/api/events`); everything else is plain
  JSON under `/api/`. Requests need the page's token and a local Host and Origin.
* `power.py` only ever stops processes that listen on a configured service port **and** run the
  configured program, so Sleep and Quit cannot take down something else using that port.

## Files on disk

```
data/actions.jsonl      every tool call, decision and result
data/logs/              one log per helper server, and dashboard.log
data/memory.sqlite3     only when OpenViking is unavailable
voices/                 Piper voice files
~/Documents/JARVIS/     JARVIS's workspace (relative paths land here)
~/.openviking/          OpenViking's own config and data
```
