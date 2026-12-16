# Roadmap

Built in layers. Each layer should work on its own before the next starts.

## v1: foundation (this release)
- Text + push-to-talk voice, spoken replies, wake word (experimental)
- Local brain via Ollama, swappable; optional Claude for `/cloud`
- OpenViking long-term memory with local fallback
- Guarded PC control: files, apps, shell, keyboard/mouse, system info
- Action log, dry-run mode, setup check

## v1.1: dashboard and browser (done)
- Dashboard in the Agent OS style, Stop / Sleep / Wake / Quit
- Browser control (Playwright, its own Chrome profile), cookie banners turned
  down, pop-ups pointed out, change-only page updates, `play_wordle`
- Talking interrupts JARVIS: holding the talk key stops its voice, and a new
  spoken question replaces the one still running

## v2: tool modules (next, in this order)
Each module wraps proven open-source programs, so JARVIS drives them instead
of reinventing them.
1. **Video**: FFmpeg (cut, join, convert, shrink, add music), subtitles with
   faster-whisper, yt-dlp for downloads you're entitled to
2. **Pictures**: stable-diffusion.cpp with the Vulkan backend, which runs on
   AMD cards like the RX 5700 XT. The brain pauses while a picture is made
   (8 GB of video memory is not enough for both)
3. **3D and CAD**: Blender and FreeCAD driven by Python scripts. AI image-to-3D
   models (TRELLIS, Hunyuan3D-2, Wonder3D) need an NVIDIA card, so on an AMD
   card they would go through a cloud service
4. **Calls and email**: need your own accounts and logins

## v3: always-on assistant
- Runs in the system tray, starts with Windows
- Spoken confirmations ("Shall I delete it?" "Yes") with an on-screen fallback
- Sees the screen: screenshot → vision model → "click the blue Save button"
- Learns rules from you ("ask before anything that takes over a minute") and
  keeps them in memory
- Auto-escalation: when the local model fails or is unsure, offer the cloud brain

## v4: grows with you
- Learned skills: when a multi-step task works, save the procedure to
  OpenViking `skills/` and reuse it next time
- Your documents as resources (business files, notes) searchable by meaning
- Daily briefing and reminders; links to Agent OS (your tracking platform)
- Business helpers for the store and your projects (separate module)

## Separate module: security lab
Its own module, added later, with an ownership-and-authorization gate: it
only runs against machines, networks and accounts you own or have written
permission to test, plus practice labs (CTF, HackTheBox-style). Planned:
scanning your own network, checking your own devices and passwords for
weaknesses, log analysis, a learning track. Tools that target other people or
the airwaves (jammers, tracking people, remote-access trojans, eavesdropping)
are out of scope for good.

## Not planned
- Code that rewrites itself. Growth comes through memory and saved skills,
  which you can inspect and undo.
