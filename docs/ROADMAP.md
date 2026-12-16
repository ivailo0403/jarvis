# Roadmap

Built in layers. Each layer should work on its own before the next starts.

## v1: foundation (this release)
- Text + push-to-talk voice, spoken replies, wake word (experimental)
- Local brain via Ollama, swappable; optional Claude for `/cloud`
- OpenViking long-term memory with local fallback
- Guarded PC control: files, apps, shell, keyboard/mouse, system info
- Action log, dry-run mode, setup check

## v2: always-on assistant
- Runs in the system tray, starts with Windows, one hotkey from anywhere
- Spoken confirmations ("Shall I delete it?" "Yes") with an on-screen fallback
- Sees the screen: screenshot → vision model → "click the blue Save button"
- Browser control (Playwright) for web tasks
- Auto-escalation: when the local model fails or is unsure, offer the cloud brain

## v3: grows with you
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
