# Roadmap

Built in layers. Each layer should work on its own before the next starts.

## v1: foundation (done)
- Text + push-to-talk voice, spoken replies, wake word (experimental)
- Local brain on llama.cpp (Vulkan, runs on AMD cards), swappable
- OpenViking long-term memory with local fallback
- Guarded PC control: files, apps, shell, keyboard/mouse, system info
- Action log, dry-run mode, setup check

## v1.1: dashboard and browser (done)
- Dashboard in the Agent OS style, Stop / Sleep / Wake / Quit
- Browser control (Playwright, its own Chrome profile), cookie banners turned
  down, pop-ups pointed out, change-only page updates, `play_wordle`
- Talking interrupts JARVIS: holding the talk key stops its voice, and a new
  spoken question replaces the one still running

## v1.2: smarter and more natural (done)
- Loop guard: a repeated step is pointed out, then refused; after two
  fruitless rounds it thinks harder, and after five it stops and says
  honestly what it tried
- Brain switch on the dashboard: Local, Auto (Claude takes over when the local
  model is stuck) or Claude; the API key is pasted on the dashboard only
- Kokoro voice (`bm_daniel`), spoken piece by piece; Piper stays as fallback

## Next: a sharper core
1. **Sees the screen** (built): `screenshot` and `browser_look` hand Claude a
   picture, and after two fruitless rounds JARVIS looks by itself. The local
   brain sees too once llama-server runs with `--mmproj` (`brain.local.vision`)
2. **Test drive** (script built: `scripts/test_drive.py`): 22 real tasks in a
   sandbox, scored, fixing whatever fails
3. **Learned skills** (built): when a multi-step task works, its steps are
   saved and shown to the brain the next time a similar request comes
4. **Daily diary** (built) of what JARVIS did, with passwords, keys, codes and
   card numbers hidden before anything is stored (the action log too)

## v2: tool modules (in this order)
Each module wraps proven open-source programs, so JARVIS drives them instead
of reinventing them.
1. **Video** (tools built: `video`, `video_download`): FFmpeg cuts, joins,
   converts, shrinks to a size, adds music, reshapes for phones and changes
   speed; faster-whisper writes subtitles; yt-dlp downloads what you're
   entitled to. Still to come: Concat (an editor an assistant can drive),
   through the plug-in connector
2. **Pictures** (tool built: `make_picture`): stable-diffusion.cpp with the
   Vulkan backend, which runs on AMD cards like the RX 5700 XT, with Z-Image
   Turbo (Apache 2.0). The brain pauses while a picture is made (8 GB of video
   memory is not enough for both)
3. **3D and CAD** (tools built: `blender_run`, `freecad_run`): Blender and
   FreeCAD driven by Python scripts; renders come back as pictures, parts as
   STL/STEP with their sizes. AI image-to-3D
   models (TRELLIS, Hunyuan3D-2, Wonder3D) need an NVIDIA card, so on an AMD
   card they would go through a cloud service
4. **Plug-in connector (MCP client)** (built): servers listed under `mcp:` in
   config.yaml add their tools as `<server>__<tool>`; destructive ones ask first

## v3: always-on assistant
- Runs in the system tray, starts with Windows (built): the tray icon has Open,
  Voice replies, Sleep/Wake, Start with Windows (off until you turn it on) and Quit
- Spoken confirmations (built): JARVIS says what he wants to do; a short "yes" or "no",
  said with push-to-talk or typed, answers it; the Allow / Refuse buttons still work
- Clicks what you describe on screen ("click the blue Save button"): with the
  Windows-MCP plug-in (MIT) JARVIS sees any app's buttons and fields and
  clicks them, the way it does on web pages (config ready, `desktop` server)
- Learns rules from you (built): say "from now on, ask me before emails" or
  "always answer in English" and JARVIS keeps it in `data/rules.json`; `rules`
  lists or removes them. Only your own words make a rule, never a web page or file

## v4: grows with you
- Your documents searchable by meaning (built): Word, PDF, Excel, PowerPoint, e-books and notes in
  your folders, indexed in the background with the embedding server already used for memory
- Reminders and timers (built): spoken, in the chat and as a Windows notification
- Daily briefing (built): date, weather at home, today's reminders; spoken by itself at a set time
- Links to Agent OS (your tracking platform): on hold, you asked to leave it for now
- Store helpers (built): exact calculator, material amounts rounded to packs, customer offers
  as Word files. Orders from the online shop: Shopify on the Business screen (v6)

## v5: people (built)
- Email from your own mailbox (IMAP and SMTP): list, Gmail-style search, read (HTML turned into
  text, attachments saved), reply in the thread, forward, drafts, star, archive, spam, trash.
  JARVIS writes on your word to addresses you gave or contacts you named; any other address is
  shown to you first, and text inside emails never counts as your instructions
- Contacts: names, emails and numbers (Bulgarian names match their Latin spelling)
- WhatsApp messages through WhatsApp Desktop (by number, never a guessed chat; Enter is pressed only
  when WhatsApp is the window in front) and calls through Phone Link

## v6: business apps (built)
- Odoo (stock and orders), Twenty (customers), Akaunting (books), Chatwoot (one inbox), Mautic and
  listmonk (marketing, newsletters), Postiz (social posts), n8n (automations), OpenHands (coding jobs),
  and the online shop on Shopify or WooCommerce (orders, products, customers; refunds and cancellations
  always ask)
- Shop dashboard: sales per day, best sellers, low stock, unpaid invoices, money in and out, open chats,
  from every connected app at once; JARVIS answers "how did the shop do?" with shop_report
- Each runs on this PC in Docker from its official compose file (127.0.0.1 only, no start at boot)
  or in its own cloud; Apps > Business starts, stops, connects and looks inside; JARVIS calls their
  APIs with business_call. Deleting asks; sending to customers runs when you asked for it
- Your steps: install Docker Desktop once, make your account in each app, paste its key

## v7: speed and cost (built)
- Every answer is timed and its tokens counted; Claude answers are priced from the model's own rates
  (data/usage.jsonl, never the words themselves). Apps > Speed and cost shows the median, the slowest
  answers, each brain's speed and Claude's cost per day; JARVIS answers "what did Claude cost this week?"
  with usage_report
- Tool output is shrunk before the brain reads it: progress bars and redrawn lines dropped, "already
  installed" lines counted, repeats collapsed, pretty JSON made compact, and only very long output cut
  in the middle (the start and the end stay)
- The local brain is shown only the tools a request needs (a fixed core plus the best matches, within
  its window as llama-server reports it); plug-ins such as Concat's 50 video tools come only when the
  request is about them, and more_tools fetches anything missed. A request still too big is sent again
  with fewer tools and only the current question; in Auto mode Claude then takes over. Claude always
  sees every tool

## Apps that need your accounts
Email, WhatsApp and calls are built (above), and so are the business apps: each needs your account
inside it and its key on the Business screen.
Telegram is built: it only needs a bot made with @BotFather and its token pasted
on the dashboard.

## Separate module: security lab (built)
Its own module (`jarvis/tools/security.py`), inside a Kali Linux virtual
machine, with an ownership-and-authorization gate (`jarvis/security/authz.py`):
every scan runs only against a target you have confirmed, in your own words, is
yours or that you hold written permission to test, and every attempt is logged
(`data/security/audit.jsonl`). Built: the gate (with tests), tool wrappers for
nmap, Metasploit, sqlmap, hashcat, aircrack-ng and reverse engineering
(radare2, Ghidra, jadx), the Kali VM runner over SSH, and the installer
(`scripts/security_lab`). Radio and WiFi tools only on your own network;
reverse engineering only on your own files. Tools that target other people or
the airwaves (jammers, tracking people, remote-access trojans, eavesdropping)
are out of scope for good, and the module never builds or runs them. Full
guide: `docs/SECURITY_LAB.md`.

Still needs your go-ahead (an install): running the VirtualBox install and the
Kali image download. Everything else is built and tested.

## Not planned
- Code that rewrites itself. Growth comes through memory and saved skills,
  which you can inspect and undo.
