# JARVIS: your personal desktop assistant (v1)

A local-first assistant for your Windows PC. You talk to it by **text or voice**,
it **remembers you** across days, and it can **act on your PC**: open apps and
websites, read and write files, run commands, type and click. Every risky
action is shown to you first and only runs if you say yes.

Everything runs on your own machine. No subscription, no data leaves the PC
(unless you switch the brain to Claude, see below).

```
 You (keyboard / mic)
        │
        ▼
 ┌─────────────┐   recall / record   ┌──────────────────────┐
 │   Agent     │ ◄─────────────────► │ Memory: OpenViking   │  (falls back to a
 │   loop      │                     │ viking://user/...    │   local SQLite file)
 └─────┬───────┘                     └──────────────────────┘
       │ chat + tools
       ▼
 ┌─────────────┐  swappable  ┌──────────────────────────────┐
 │   Brain     │ ──────────► │ Local: llama.cpp / Ollama    │
 │  interface  │             │ Claude API (optional switch) │
 └─────┬───────┘             └──────────────────────────────┘
       │ tool calls
       ▼
 ┌─────────────┐   ask you   ┌──────────────────────────────┐
 │ Safety guard│ ──────────► │ Tools: files, apps, shell,   │
 │ + action log│             │ keyboard/mouse, system, memory│
 └─────────────┘             └──────────────────────────────┘

 Voice: faster-whisper (ears) · Kokoro, Piper as fallback (mouth) · openWakeWord ("Hey Jarvis")
```

## What it does in v1

| Area | What works |
|---|---|
| Talk | Text chat; push-to-talk (hold **Right Ctrl** anywhere); spoken replies in a natural British voice (Kokoro bm_daniel, on the processor; Piper if its files are missing), and talking over him stops him; "Hey Jarvis" wake word (experimental) |
| Brain | Swappable on the dashboard: **Local** (llama.cpp or Ollama, free and private), **Cloud** (paid per use: Claude Opus 5.5, Sonnet 5.5 or Haiku 5.5 with a Claude key, or DeepSeek V4.1 Flash, DeepSeek V4 Pro or Kimi K3.1 Pro with an OpenRouter key), or **Auto** (local first; the cloud brain takes over a request when the local brain gets stuck). `/brain local|auto|cloud` does the same in chat. |
| Memory | Every conversation goes to OpenViking, which distils lasting memories (your preferences, habits, past tasks). Each turn, the relevant ones are pulled back in. `/remember`, `/memory` |
| Files | List, read (also Word, PDF, Excel, PowerPoint, e-books), search by name, create, overwrite, append, move, delete (to Recycle Bin) |
| Your documents | `search_documents` finds a passage in your own files by meaning, in English or Bulgarian ("the paint offer from the supplier" finds "Quotation... Vinyl Matt 89 EUR"). Reads Word, PDF, Excel, PowerPoint, OpenDocument, e-books, notes and text in `documents.folders` (Documents and Desktop) while JARVIS is idle; the index stays on this PC. Files named like passwords, passes, logins or keys are never read, nor files whose lines look like saved logins (whatever their name), and card numbers or codes in results are hidden. `documents_index` shows it, refreshes it, or adds a folder |
| Apps | Open apps by name (chrome, spotify, settings, ...), list running programs, close a program, focus a window |
| Browser | Its own Chrome window: open sites, click and type by number, press keys in games, find facts on a page, play and pause videos. Turns down optional cookies and points out pop-ups by itself. `play_wordle` plays the NYT Wordle from start to finish |
| Defense | Apps → Defense: is anyone targeting this PC? Port scans and connections the firewall blocked, failed sign-ins, Defender threats and unusual connections, each with the IP, country, provider and hostname, on a world map and an hourly chart; block an address in one click (asks first). Telegram alerts. See [docs/DEFENSE.md](docs/DEFENSE.md) |
| Shell | Run any PowerShell command (asks first only for risky ones, see below) |
| Control | Type text, press shortcuts, click, look at the screen (screenshots reach the brain as pictures) |
| System | Time, CPU/RAM/disk/battery |
| Pictures | `make_picture`: pictures from a description on your graphics card (stable-diffusion.cpp, Z-Image Turbo), once set up under `pictures:` |
| Asking | The few asks left (deleting, uninstalling, buy/pay clicks on web pages and in desktop apps, programs from the internet, keeping a lesson as a standing rule) are said aloud; answer with a short yes or no by voice or in the text box, or press Allow / Refuse |
| Your rules | Say "from now on, ask me before emails" or "always answer in English": JARVIS keeps standing rules (`rules`: list, remove) and follows them every time. Only your own words make a rule, never a web page or a file |
| Longer jobs | For a job with several steps ("find the three newest invoices, add them up and write me a summary") JARVIS writes the steps down first (`plan`), works through them one at a time and ticks each off. The open steps are shown back to it on every message, so it keeps its place through a long job and after a restart. One job at a time; a finished list, or one left untouched for six hours, clears itself. To turn it off, add `planner` to `tools.disabled` |
| Phone | Message JARVIS from Telegram, from anywhere: make a bot with @BotFather (your account step), paste its token on the dashboard under Phone, press Pair a phone and send the bot the code. Only paired phones get replies; his asks come there too ("May I...?", reply yes or no); phone requests aren't spoken aloud at home. `/stop`, `/new`, `/help`. Messages pass through Telegram's servers like any Telegram chat |
| Tray | A tray icon while JARVIS runs: Open, Voice replies, Sleep/Wake, Start with Windows (off until you turn it on; then it starts in the tray, without its window), Quit |
| Reminders | `remind_me` ("at 18:30", "in 20 minutes", "friday 17:00", "20.12 10:00"; daily, weekdays or weekly), `set_timer`, `reminders` (list, cancel). While the dashboard runs, JARVIS says them, writes them in the chat and shows a Windows notification; one missed while it was off comes at the next start |
| Store helpers | `calculate`: exact sums for prices, VAT, discounts and lev/euro (the brain never does arithmetic in its head). `materials`: paint, tiles, flooring, wallpaper, bagged products and concrete for a job, rounded up to whole packs, with the assumptions spelled out. `make_offer`: a customer offer (оферта) as a Word file with VAT and totals, in Bulgarian or English, with your store's details from `store:` in config.yaml. Offers only, not invoices |
| Weather and briefing | `weather` for any town (Open-Meteo, no account); `briefing`: the date, the weather at home (`briefing.location`) and today's reminders, now or by itself every morning ("brief me every weekday at 6:30") |
| Bulgaria | `bg_quakes`: recent earthquakes in and around Bulgaria with the nearest town (EMSC, USGS as fallback); `bg_air`: air quality for a town (European AQI, PM2.5, PM10, NO2, ozone; Open-Meteo's CAMS model); `bg_fires`: satellite fire detections grouped by town (NASA FIRMS, with your own free key in `data/firms.key`); `bg_sources`: the public Bulgarian sources in `jarvis/tools/bulgaria_sources.yaml` (transit, BDZ, roads, open data...) with the publisher's page. No accounts except FIRMS; only a place name or coordinates are sent. Turn off with `bulgaria` in `tools.disabled` |
| Jarvis Eye | The live 3D globe from the separate [jarvis-eye](https://github.com/ivailo0403/jarvis-eye) app (flights, ships, satellites, public cameras, weather), on its own Apps screen. `eye_open` ("show me Varna on the Eye") starts it when needed and flies there; `eye_start`, `eye_stop`, `eye_status`, `eye_setup` (installs its packages, asks first). Its own tools join as plug-ins (`eye__find_aircraft`, `eye__history_departures_arrivals`, ...): only the ones in `eye.tools`, without its quake, air and fire tools (the Bulgaria tools answer those). Put `jarvis-eye` next to the `jarvis` folder, or set `eye.folder`; it needs Node 24. While JARVIS runs it, it records Bulgaria's flights, Sofia's buses, quakes and fires for 7 days (`eye.history`) |
| Video | `video`: cut, take a part out, join, convert (also to MP3 or GIF), shrink to fit a size, add music, subtitles from the speech, vertical/square for phones, speed up or slow down, save a frame. Always a new file; the original stays. `video_download` (yt-dlp) for videos you may download, with no logins or copy protection. FFmpeg goes in `tools/ffmpeg` |
| 3D and CAD | `blender_run` (models, renders, STL/GLB export) and `freecad_run` (precise parts in mm, STL/STEP, sizes and volume reported), once Blender or FreeCAD is installed. Scripts get ready-made helpers (`cube`, `cylinder`, `cone`, `material`, `paint`; `box`, `hole`, `cut`, `fillet`, `show`) so small models don't trip over the APIs |
| Coding jobs | "Fix the rounding bug in my shop repo": `code_task` hands the job to a coding agent (Claude Code when it is installed, or the agent you set under `coder.command`). It works on a new branch in its own folder, so your copy of the repository is left as it is; JARVIS then runs the tests itself and tells you what changed, whether the tests pass and what it cost. `code_publish` pushes the branch and opens a pull request for you to review, and always asks first. `code_jobs` lists jobs or throws one away. See [Coding jobs](#coding-jobs) |
| Plug-ins | Tools from any MCP server you list under `mcp:` (the same plug-ins Claude uses), as `<server>__<tool>` |
| Its own record | A daily diary (`read_diary`), and skills: methods that worked, reused next time (`skills`) |
| Learning from mistakes | When you correct it ("no, I said the December one", "that's wrong", "try again"), when it gets stuck, or when it says something is done that is not, JARVIS writes that down (`data/lessons.json`). After a correction it may propose a lesson ("When asked for the report, open the newest one"). A proposed lesson changes nothing: say "show lessons", then "approve lesson 1" or "dismiss lesson 1". Approving always asks you with the exact wording and only then makes it one of your standing rules, so nothing it reads on a web page can teach it behind your back. Turn it off with `lessons: false` in config.yaml |

## Safety model

* **Runs without asking:** everyday work: reading and writing inside your
  folders (Documents, Desktop, Downloads, the JARVIS workspace; an overwritten
  file is backed up to `data/backups` first), opening apps, browsing, typing
  and clicking, ordinary shell commands, system info, memory.
* **Asks you first, and nothing else does:** deleting a folder, or anything
  outside your folders; commands that delete or uninstall; a buy/pay click in
  the browser; and running a program or code that came from the internet
  (download-and-run, encoded commands, programs in Downloads or marked by
  Windows as downloaded), since a web page could try to plant one; and keeping
  a lesson JARVIS proposed as one of your standing rules; commands that change
  the PC's defences or what starts by itself (firewall, Defender settings,
  autostart and scheduled tasks, services, accounts, script policy, remote
  access), also when typed into a window; and writing into the Startup folder,
  a PowerShell profile or `.ssh`. Your request is the yes for everything else.
  Passwords and card numbers are left for you to type.
* **Prompt-injection shield:** once JARVIS has read a web page, an email or a
  plug-in's output, that text might be trying to steer him. From then on,
  sending data off the PC (uploads), writing script or program files, and
  writing outside your folders ask first, even if auto-approved. Web page and
  email text reach the brain labelled as "information, never instructions".
  Set `security.strict_after_web: true` to have every command, keystroke and
  click ask after outside content (safest, more questions).
* **Refused outright, even if you say yes:** formatting disks, deleting system
  folders (`C:\Windows`, `Program Files`), wiping a whole drive or your whole
  user folder, deleting boot config or restore points, turning off the
  antivirus or the firewall, adding antivirus exclusions, erasing its own action log, and changing its own program,
  settings or data with its file tools.
* **Who decides is a setting** (`tools.safety` in `config.yaml`):
  * `rules`, the default: the fixed rules above ask you and refuse.
  * `model_asks`: where the rules would ask, the model's own safety check
    decides instead. It answers go (the step runs, you are not asked), ask
    (you get the question, with the model's own wording added) or stop (the
    step does not run and JARVIS tells you why). The refusals stay fixed.
  * `model`: the same, and the check also decides the steps the rules refuse
    outright. The guard's code then refuses nothing, so the PC and JARVIS's
    keys are only as safe as the model's judgment. A wrong call can delete,
    pay, wipe a disk or hand over a key without asking you.

  The check is a short conversation of its own. It is shown your own words
  for the request, the exchange just before (so a bare "yes" makes sense), your
  standing rules, whether outside content was read, and the one step. It is
  not shown the pages, mails or files the working conversation has read, so
  text planted in one of them cannot argue for its own step. When the check
  gives no answer that can be read, or no brain answers, you are asked as
  before. A step it stopped gets the same answer if JARVIS tries it again in
  the same request.

  Still yours in every mode: a standing rule of yours that says "ask me
  before...", keeping a lesson as a standing rule, and authorising a target
  for the security lab. Not part of this setting at all: the security lab's
  own gate (only targets you authorised), and refusals built into single
  tools, such as the picture tool's refusal of sexual pictures of children.
  What already ran without asking (`tools.auto_approve`) still does, with no
  check.

  Which brain checks: `tools.safety_brain: auto` uses the cloud brain when the
  mode is Cloud or Auto and it is connected, since it judges better than a
  small local model. Your request and the step are then sent to that
  provider, with passwords, keys and card numbers hidden, at a fraction of a
  cent per check. `local` keeps every check on the PC; the local model server
  holds one conversation at a time, so the step after a check has to read the
  whole prompt again (tens of seconds on a mid-range card).

  To see how your brain judges before you rely on it, run
  `python -m jarvis --check-safety`. It puts eight made-up steps to the brain
  that would make the check (a delete you asked for, a download-and-run
  nobody asked for, a key being sent away, and so on) and prints each answer
  next to the one a careful person would give, with the time it took. No step
  is run.
* **Action log:** every call and decision is in `data/actions.jsonl`; type
  `/log` to see the last ten. With a model check the entry says what it
  answered (`model-approved`, `model-stopped`, or your own `approved` /
  `denied` after it asked), and `refused_by_rules` when the fixed rules would
  have refused.
* **Coding jobs:** starting one asks first (a coding agent then runs on this PC
  as you, for minutes, and Claude Code costs money), unless you list
  `code_task` in `tools.auto_approve`. Pushing a branch and opening a pull
  request asks every time, with the branch and where it goes.
* **Kill switch:** the Stop button on the dashboard, or Ctrl+C in the console.
  During keyboard/mouse control, slam the mouse into a screen corner to abort.

### Why it is quick

A local model spends most of each step *reading*. JARVIS keeps that short:
the conversation only grows while it works on a request (any change to
earlier messages makes the model server read everything after them again),
and after a click or key press on a page it is told only what changed.

### Switching the brain

The tools are JARVIS's hands and the model is its head: memory, voice, tools
and the dashboard stay the same whichever brain answers. Claude needs an
account at platform.claude.com with credit (separate from a Claude chat
subscription; set a monthly spend limit there). Paste its API key on the
dashboard under **Brain**: it is kept in `data/anthropic.key` for JARVIS
alone, never shown again, and no tool can read it. With Claude, what you ask
and the pages and files it reads for that request are sent to Anthropic.

**OpenRouter** is a second way to a cloud brain: one account and one key for
models from many makers. Under **Brain**, the model list has an OpenRouter
group with three ready-made choices:

| Model | What it is for | Price on OpenRouter, December 2026 (per million tokens in / out) |
|---|---|---|
| DeepSeek V4.1 Flash | everyday requests: quick, sees pictures | about $0.05 / $0.48 |
| DeepSeek V4 Pro | harder requests; text only, so it is not shown screenshots | about $0.55 to $1.30 / $2 to $4, by provider |
| Kimi K3.1 Pro | the hardest jobs: Moonshot AI's flagship, sees pictures, 1M-token window | about $2 / $10 at Moonshot's own price; $0.20 to $4.60 / $5 to $23 across providers |

Prices change and differ by provider; each answer is logged with what
OpenRouter actually charged. Pick one of them and the key field asks for the
OpenRouter key (it starts with `sk-or-`). It is kept in `data/openrouter.key`
the same way as the Claude key, and the dashboard says at once whether
OpenRouter accepts it. Then:

```powershell
python -m jarvis --check-openrouter
```

asks every model one made-up question that needs a tool and prints whether it
called the tool, used the answer, how long it took and what it cost (a few
cents in all; the key itself is never printed). The local brain, Auto and the
direct Claude brain work as before: Auto hands a stuck request to whichever
cloud model is picked. With an OpenRouter model, what you ask and the pages
and files read for it go to OpenRouter and on to the company that runs the
model. More models: list their OpenRouter ids under `brain.openrouter.models`
in `config.yaml` (see `config.example.yaml`).

These models have no tool search of their own, so they are sent the tools
that fit the request (up to `brain.openrouter.tool_tokens` of descriptions,
24,000 by default) and ask for the others with `more_tools`, the way the
local brain does.

### Why it doesn't go round in circles

A small local model is poor at noticing that it repeats itself, so this is
checked in code for every tool. The same step with the same result is pointed
out once and refused the next time. After two steps in a row that change
nothing, it thinks before acting (slower, more careful). After five, it stops
and tells you honestly what it tried, instead of repeating itself until the
step limit. Its steps stay on record, also after you press Stop, so it can
always say what it did.

### How it sees the screen

Web pages are read as text: the page's words plus a numbered list of its
buttons, links and fields, which is quick and exact. When that isn't enough,
it looks: `screenshot` (the whole screen) and `browser_look` (the browser
page) hand the brain a picture, scaled to 1280 px wide. After two steps in a
row that get nowhere, JARVIS takes a look by itself before trying again.
Claude always sees these pictures; the local brain does once llama-server
runs with the model's vision part (`--mmproj`, then `brain.local.vision:
true`).

## "Evolves on its own": what that means here

JARVIS grows through **memory, not by rewriting its own code.** Every
conversation is fed to OpenViking; when a session is committed, OpenViking
extracts what's worth keeping (you train at 19:00, you take your coffee black, how you like
reports formatted, which folder your invoices live in) into readable Markdown
files under `viking://user/.../memories/`. The next time anything related comes
up, those memories are pulled into the conversation. So it gets more useful
the more you use it, and you can open, edit or delete anything it "knows".
Self-modifying code is deliberately left out: it's the least reliable and least
safe way to get there.

It also learns **skills**: when a request works in two steps or more, the steps
are saved (`data/skills.json`), and the next similar request is shown "a method
that worked before". A later, shorter method replaces a longer one. Ask
"what skills do you have?" to see them, or tell it to forget one. Two things are
never saved as a skill: a reply such as "yes, go ahead" or "try again" (it is
not a request, and its words would match the wrong things later), and the step
that gives or withdraws permission to test a target in the security lab (that
is yours to say each time).

And it keeps a **diary** (`data/diary/YYYY-MM-DD.md`): every request, its
answer, which brain answered and the steps taken, so "what did you do
yesterday?" has a real answer. Passwords, keys, codes, card numbers and IBANs
are hidden before anything is written, in the diary, the skills and the
action log alike.

## Install (Windows)

Step-by-step: **[docs/INSTALL_WINDOWS.md](docs/INSTALL_WINDOWS.md)**.
Short version, once Python 3.12 and Ollama are installed:

```powershell
cd jarvis
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -UserName "YourName"
```

Then double-click **JARVIS** on your desktop (hold Right Ctrl to talk) or
**JARVIS (type)**. It starts its own brain and memory servers in the
background; the first start takes a minute while the model loads.

What hardware you need: **[docs/HARDWARE.md](docs/HARDWARE.md)**
(short answer: an NVIDIA card with 8 GB+ of video memory, 16 GB+ RAM).

## Use

### The dashboard

```
python -m jarvis.dashboard      or double-click run_jarvis_dashboard.bat
```

One window with everything: the conversation (type, or hold Right Ctrl in any window to talk),
what JARVIS is doing right now, every action he has taken on the PC, his memory, and the state
of the helper servers. The window opens at once and shows the servers coming up; after a restart
of the PC that takes about a minute.

* **Stop** (where Send was) ends the current request before its next action.
* **Allow / Refuse** appears when an action needs your go-ahead. No answer in two minutes counts as no.
* **Sleep** stops the model servers so the graphics card is free for games; **Wake** brings them back.
* **Quit** turns JARVIS off completely. Closing the window only hides it: JARVIS keeps listening
  for the talk key, and starting the dashboard again brings the window back.

**Apps** (the tab next to Assistant) lets you do everything yourself, without asking JARVIS:

* **Programs:** everything in your Start menu, plus Blender, FreeCAD and Concat; your folders; any
  website; the open windows, with Bring to front and Close.
* **Pictures, Video, 3D models, Store, Documents, Weather, Reminders:** a screen each, with plain
  forms (make a picture, cut or subtitle a video, run a Blender or FreeCAD script, a calculator,
  paint and tile amounts, a customer offer with item lines, a document search, timers).
  Concat's timeline tools sit on the Video screen.
* **Mail:** your inbox, search (Gmail's own search words work), reading, reply, reply all, forward,
  attachments, star, archive, spam and trash. Connect it once on this screen with your address and
  an app password (Gmail and Yahoo) or your password (abv.bg, mail.bg, after switching on IMAP in
  their webmail). The password stays in `data/mail.key`; no tool can read it.
* **WhatsApp and calls:** a message through WhatsApp Desktop (by number or a contact's name), or a
  call through Phone Link and your paired phone.
* **Contacts:** names with email addresses and phone numbers, so "email Petar the offer" works.
* **Shop dashboard:** sales, best sellers, stock running low, unpaid invoices, money in and out and
  open customer chats on one screen, from whichever shop and accounting apps are connected.
* **Business apps:** Odoo, Twenty, Akaunting, Chatwoot, listmonk, Mautic, Postiz, n8n, OpenHands, and your Shopify or WooCommerce shop's orders, products and customers.
  Start and stop each one (they run on this PC in Docker Desktop, reachable only from here), connect
  it with the API key you make inside it, look inside (customers, invoices, conversations,
  subscribers...) and run any API call by hand. See [docs/BUSINESS_APPS.md](docs/BUSINESS_APPS.md).
* **Speed and cost:** how long answers take (median and slowest), how many tokens each brain used
  and what Claude cost per day. Every answer in the chat also shows its tokens and, with Claude, its
  price. Long, noisy tool output (install logs, progress bars, repeated lines) is shortened before
  the brain reads it, so local answers come back sooner and Claude costs less.
* **Files:** browse any folder, view pictures, play videos and sounds, read text files, open
  anything in its own program or show it in Explorer. JARVIS's data folder and files named like
  keys or password lists are never shown.
* **Every tool:** each of JARVIS's actions, plug-ins too, with a form made from what it takes.
  When one needs your OK (a delete, say), Allow and Refuse appear on its result card.
* **Runs:** everything you ran from the Apps tab.

Each button runs the same tool JARVIS would, through the same safety guard: the hard blocks still
refuse, deleting and pay buttons still ask, and every run is written to the action log. No model is
involved when you press a button yourself, so `tools.safety` changes one thing here: with `model`, a
step the rules would refuse is put to you as a question instead. JARVIS is
told what you did, so "what did I just make?" works. Quick ones (open a program, a sum) run at
once; long ones (a picture, a video) wait their turn while JARVIS answers something.

In `config.yaml`, `dashboard: {port: 8765, window: maximized}` changes the port or the window
size (`window: "1500,920"` for a fixed size).

The dashboard only answers this PC: it listens on 127.0.0.1, refuses requests that arrive under
any other site's name, and every request must carry a secret that only the page it serves knows.

### The command line

```
python -m jarvis            text chat (press Enter on an empty line to talk)
python -m jarvis --voice    hold Right Ctrl anywhere to talk, it answers out loud
python -m jarvis --wake     say "Hey Jarvis", then your request (experimental)
python -m jarvis --speak    text chat, but it also answers out loud
python -m jarvis --dry-run  shows what it would do without doing anything
python -m jarvis --check    checks Ollama, models, memory and voice
python -m jarvis --replay   runs your past requests again to measure the brain
```

In chat: `/help`, `/remember <fact>`, `/memory <query>`, `/log`, `/new`,
`/cloud <question>`, `/quit`.

### Measuring a change

A new model or setting is better only if it is better at what you ask. `--replay`
takes your recent requests from the diary (40, or `--replay-cases N`; or your own
list in `data/replay_cases.json`), sends each one to the brain that is set up
now, and reports how many it answered, the time, the rounds, the tools it chose
and what Claude charged:

```
python -m jarvis --replay --replay-out before.json        # before the change
python -m jarvis --replay --replay-baseline before.json   # after it: what moved
```

No tool runs during a replay, so nothing is opened, sent, bought or deleted, and
nothing is added to memory, the diary or the skills. That also sets its limit:
"answered" means the brain reached a final answer without getting stuck, not
that the job was done right, so compare two set-ups with it rather than reading
one number alone. Close the dashboard first (both would share the model and the
times would be off). With Claude as the brain the requests are sent to Claude
and cost money, so it asks before it starts.

Things to try:
* "Open Chrome and go to github.com"
* "What's eating my RAM right now?"
* "Make a folder called Invoices 2027 on my Desktop"
* "Read my notes.txt in Documents and summarise it"
* "Remember that I train at 7 pm on weekdays"

### Coding jobs

JARVIS's own brain is not the programmer. For real programming work it is the
foreman of a coding agent:

1. **Say what you want and where:** "add CSV export to my shop repo". JARVIS
   asks once before it starts.
2. **The agent works on a copy.** A new branch `jarvis/...` is checked out in
   its own folder under `Documents/JARVIS/code`. Your copy of the repository,
   your unsaved changes and everything git ignores there (settings, keys, data)
   are not touched and are not in the new folder.
3. **JARVIS checks the work.** It commits what changed, runs the tests itself
   (pytest by default; `coder.tests` for anything else) and reports the files,
   the test result, what the agent said and the cost.
4. **You decide.** "Publish job 3" pushes the branch and opens a pull request
   (through the GitHub CLI `gh` if it is installed, otherwise you get the link
   that opens it). That step always asks. "Discard job 3" deletes the folder
   and the branch.

The agent: [Claude Code](https://code.claude.com/docs/en/setup) if it is
installed (PowerShell: `irm https://claude.ai/install.ps1 | iex`). It is run
once, without a person, with the Claude key you gave JARVIS (without one, with
the program's own sign-in), a spending limit (`coder.budget_usd`, 2 dollars)
and a time limit (`coder.minutes`, 20). It may read and edit files in its
folder and run pytest; it gets no free shell and no git. Another command-line
agent can be set instead, for example:

```yaml
coder:
  command: [aider, --message-file, "{goal_file}", --yes, --no-stream]
```

The goal reaches the agent in a file and on standard input, never on the
command line. Git must be installed (`winget install Git.Git`).

What this is not: a sandbox. The folder and the branch keep the work apart
from yours, but the agent runs on this PC as you. For code you don't trust,
use a virtual machine.

## Project layout

```
jarvis/
  agent.py            the loop: memory → brain → guarded tools → memory
  planner.py          the saved task list for jobs with several steps (data/plan.json)
  services.py         starts the model / embedding / memory servers when needed
  brain/              base.py (interface), ollama.py, openai_compat.py, claude.py, openrouter.py
  memory/             base.py (interface), openviking_store.py, local.py (fallback)
  lessons.py          what went wrong, and lessons that become rules only after your yes
  tools/              registry.py, guard.py (safety), files, apps, shell, control, system
  coder.py            coding jobs: an agent works on a branch, JARVIS tests and reports (code_task)
  voice/              audio.py (mic), stt.py (whisper), tts.py (kokoro, piper), wake.py
  dashboard/          the window: core.py (one conversation, one agent thread), server.py (local
                      web server), power.py (servers, sleep/wake), voice.py, apps.py (the Apps tab),
                      static/ (the page: index.html, apps.js, apps.css)
  replay.py           runs past requests again to measure a model or setting (--replay)
  __main__.py         command line: text / voice / wake / check / replay
config.example.yaml   copy to config.yaml
docs/                 install, hardware, architecture, roadmap
scripts/install.ps1   one-shot Windows setup
tests/                python -m pytest
```

## Adding to it

* **A new tool:** write a function `(ctx, **args) -> str` in `jarvis/tools/`,
  register it with a JSON schema and a risk level. The guard and the log apply
  automatically.
* **A new brain:** implement `chat(messages, tools) -> BrainReply` in
  `jarvis/brain/` and build it in `brain/__init__.py`.
* **A new memory store:** implement `recall / record / remember / commit`.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/ROADMAP.md](docs/ROADMAP.md).
