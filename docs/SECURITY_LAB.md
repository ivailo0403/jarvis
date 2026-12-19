# The ethical-hacking lab

A real pentester's toolkit, built into JARVIS as a module, run inside an isolated
Kali Linux virtual machine, with one rule standing in front of every action: you
only ever touch targets that are **yours**, or that you hold **written permission**
to test. The code enforces that; it is not a motto.

This is for learning to defend and to test properly: your own network, your own
devices, your own programs, and the legal practice labs made for this. Used that
way it is powerful and completely above board.

---

## How it is put together

```
You  ─►  JARVIS (Windows)  ─►  authorization gate  ─►  Kali VM (isolated)  ─►  target
                                   │                        │
                            grants + audit log         nmap, sqlmap, msf,
                          (data/security/)             hashcat, aircrack,
                                                        r2, jadx, ghidra …
```

- **Everything runs inside the Kali VM.** JARVIS on Windows never runs an attack
  tool itself; it reaches the VM over SSH (`jarvis/security/vm.py`). The VM is
  isolated (its own host-only network plus NAT), so the host and your real work
  are never in the blast radius.
- **The authorization gate** (`jarvis/security/authz.py`) sits in front of every
  tool. No grant for a target → nothing runs, and the refusal is logged.
- **The audit log** `data/security/audit.jsonl` records every grant, every scan,
  and every refusal, append-only. `data/security/grants.json` holds the active
  authorizations.

## The authorization gate (rules of engagement, in code)

You authorize a target simply by running a tool against it. The first time you
scan a target that isn't on your authorized list, JARVIS shows you one **Allow /
Decline** prompt that names the exact target and says that approving authorizes
it; on Allow, the target is added to your authorized list *and* the scan runs. No
separate step, and you are never refused and sent elsewhere to authorize first.
You can also authorize ahead of time in your own words ("JARVIS, this is my lab
network, 192.168.56.0/24 — authorize it", which calls `authorize_target`, e.g. to
set an expiry or record a written-permission reference).

Either way the grant is saved **only** when you approve a prompt that names the
exact target (an Allow click in the dashboard, or a spoken/typed "yes"). That
approval can never be auto-approved, and a web page, file or tool result can never
create a grant without it — the human confirmation on a named target *is* the
gate. The kinds of target:

- **network** — an IP, hostname or CIDR. Private/own ranges (192.168.x, 10.x,
  etc.) are fine. A **public** address is refused unless you set
  `basis = written-permission` and give a `permission_ref` (where the signed
  authorization is kept). A public range wider than a `/24` is refused outright —
  the lab is for named hosts and small owned ranges, never internet-wide sweeps.
- **web** — a URL you own or are permitted to test (e.g. your own site, or DVWA).
- **wifi** — must be marked `own_network`. Radio tools never run against a network
  that is not yours.
- **file** — a file on your PC (a program, firmware, APK) to reverse-engineer. The
  path must be a real file inside your allowed folders.

Grants can carry an expiry (`hours`). `list_authorizations` shows them;
`revoke_authorization` removes one. If a target slips into a tool's *options*
without a grant, the gate catches that too and refuses.

**One approval per target, not per run.** The first scan of a new target asks
(and that Allow authorizes it); after that, every tool runs against it without
asking again — no re-prompting for each scan, each sqlmap, each Metasploit module.
When a public address or a URL is authorized this way, the grant records that you
confirmed you have permission. Every run is written to the audit log, and you can
`revoke_authorization` at any time. (If you ever want a specific tool to ask again,
a standing rule like "ask before you scan" still makes it prompt.)

## The toolkit

| Tool | What it's for | JARVIS tool |
|------|---------------|-------------|
| **nmap** | Map a host/network: open ports, services, versions | `nmap_scan` |
| **Metasploit** | Exploitation framework; run modules/resource scripts | `msf_run` |
| **sqlmap** | Find and exploit SQL injection in a web app | `run_sqlmap` |
| **hashcat** | Crack *your own* password hashes (test their strength) | `hashcat_crack` |
| **aircrack-ng** | Test *your own* WiFi: capture a handshake, check the key | `wifi_scan`, `wifi_capture` |
| **Wireshark / tshark** | Watch traffic on your own network | (in VM; GUI + `tshark`) |
| **Burp Suite** | Web proxy for testing your own apps | (in VM, GUI) |
| **radare2 / Cutter** | Reverse-engineer binaries | `analyze_file` |
| **Ghidra** | Decompiler for your own programs/firmware | (in VM; `ghidra`) |
| **jadx** | Decompile your own Android APKs | `decompile_apk` |

Burp Suite, Wireshark's GUI, Cutter and Ghidra's GUI are driven inside the VM's
desktop (open the VM window); the command-line tools are driven by JARVIS.

**x64dbg** is a Windows debugger, so it lives on the Windows host, not in Kali —
for stepping through your own `.exe` files. (Ghidra/radare2 cover static analysis
in the VM.)

## A learning track (start small, build up)

1. **Foundations** — how TCP/IP, DNS, HTTP and TLS actually work; the Linux
   command line. Scan your *own* lab network with nmap and read what it tells you.
2. **Web** — the OWASP Top 10 on **DVWA** (installed in the VM) and the free
   **PortSwigger Web Security Academy** labs. Then `run_sqlmap` against DVWA.
3. **Exploitation** — Metasploitable / HackTheBox / TryHackMe boxes: enumerate,
   find a weakness, get a shell, understand *why* it worked and how to fix it.
4. **Passwords** — make your own hashes, crack them with hashcat, learn what makes
   a password actually strong.
5. **Your own WiFi** — capture your own handshake, test your passphrase (needs a
   monitor-mode USB adapter — see below).
6. **Reverse engineering** — your own small programs and CrackMe challenges with
   radare2, Ghidra and jadx.
7. **Defense** — read the logs, spot the scans you just ran, learn to harden.

### Legal practice targets (point the tools here, not at strangers)

- **DVWA** — installed in your VM by the provisioner (`http://127.0.0.1:8080`).
- **PortSwigger Web Security Academy** — free, in-browser, made to be attacked.
- **TryHackMe**, **Hack The Box**, **VulnHub** — purpose-built vulnerable machines
  and guided rooms. These are yours to attack by design.
- **OverTheWire**, **PicoCTF**, **Root-Me** — wargames and CTFs.

## Setup (the one-time steps you run)

1. `powershell -ExecutionPolicy Bypass -File scripts\security_lab\install_kali_vm.ps1`
   — installs VirtualBox if needed, downloads and **checksum-verifies** the
   official Kali image, imports it isolated, makes JARVIS's SSH key.
2. Inside the VM once: `sudo bash provision_kali.sh "<paste the .pub key>"` —
   makes the `jarvis` user, installs the toolkit, sets up DVWA.
3. In `config.yaml`: fill the `security.vm:` block (host `127.0.0.1`, port `2222`,
   user `jarvis`, key `data/security/kali_id_ed25519` — the installer prints these).
   That's all it takes to turn the lab on; the tools are already on the dashboard.
4. Say "check the lab" → `lab_status` should list every tool as installed.

## Using it — on the dashboard, or through JARVIS

The lab has its own screen: **Apps → Security lab**. From there, by hand and without
talking to JARVIS, you can check the lab, see and add your authorized targets, and
run any tool from a form. The intrusive ones show an **Allow / Refuse** card before
they run, exactly as when JARVIS runs them, and everything is logged. You can also
just tell JARVIS ("scan my lab network", "test my site for SQL injection") and it
uses the same gated tools. And the Kali VM is a full Linux desktop you can open and
drive yourself — Burp, Wireshark, Metasploit, all of it, hands-on.

The tools appear on the dashboard as soon as the module is on (it is, by default —
add `security` to `tools.disabled` in config to hide it). Until the VM is set up and
`security.vm.host` is filled in, each tool politely says the lab isn't installed yet.

## Strix (AI pentesting agents)

[Strix](https://github.com/usestrix/strix) is connected as its own screen, **Apps → Strix**,
and as tools JARVIS can use: `strix_scan`, `strix_terminal`, `strix_dashboard`, `strix_model`,
`strix_runs` and `strix_report`. Strix runs on Windows itself (not in the Kali VM), with its agents
inside Strix's own Docker sandbox, so Docker Desktop must be running.

There are two ways to run it:

- **Start scan** (`strix_scan`) runs Strix quietly in the background (`--non-interactive`) and
  brings the findings back to JARVIS. Good for voice, chat, and "just tell me what it found".
- **Open live terminal** (`strix_terminal`) opens Strix's own full-screen terminal in a window of
  its own, exactly as when you run Strix yourself: you watch the agents work and type more
  instructions to them while it runs. The AI key is handed to that window's process only, never
  saved into your Windows environment. The run still lands in Strix's runs folder, so its findings
  and report appear on the Strix screen afterwards. Leave the target empty to pick it inside the
  terminal. In this mode Strix's own budget cap isn't passed, so watch the cost in the terminal.

**Strix dashboard** (`strix_dashboard`) starts `strix view`, Strix's own web page of your runs (live
and finished), and opens it in the browser; close its small terminal window to stop it.

- **Targets.** A folder of your own code (inside JARVIS's allowed folders) or a git repository
  URL is reviewed as code, with no authorization needed. Any other URL, host or IP is a live
  target. Unlike nmap and sqlmap, Strix does not need a separate `authorize_target` step: the one
  Allow / Refuse prompt on the scan *is* the authorization. The prompt names the target and says
  that approving it authorizes security testing of that target and adds it to your authorized list,
  so approve only for a site or server you own or have written permission to test. A target you
  already authorized just reuses its grant. Every live run is logged, and you can revoke a target
  on the Security lab screen like any other.
- **Asking first.** `strix_scan` and `strix_terminal` always show Allow / Refuse before they start,
  and can never be auto-approved. Approving the terminal on a live target authorizes it the same way.
- **Setup.** Install Strix yourself (its own installer, or `pipx install strix-agent`), then in
  `config.yaml` set `strix.command` to its `strix.exe`.
- **AI model.** Pick it on the Strix screen, or tell JARVIS ("use DeepSeek V4 Pro for Strix"); the
  choice is kept in `data/settings.json`. The list starts with **My own LLM**: JARVIS's local model
  (`brain.local`, e.g. llama.cpp on this PC), free and private, but slower, shared with JARVIS
  (he waits while Strix uses it), and its context window is usually far too small to hold a scan (a real scan can send 50k+ tokens), so most scans fail with a context-size error on it — use it only for very small targets, or point `brain.local` at a model server started with a much larger context, otherwise a cloud model. Then JARVIS's own OpenRouter models (and any added
  under `brain.openrouter.models`), then these extra providers:
  - **GLM-5.3 (OpenRouter)** — `openrouter/z-ai/glm-5.3`, on JARVIS's OpenRouter key.
  - **ChatGPT (your subscription)** — `chatgpt/gpt-5.4`. Uses your ChatGPT sign-in, no key: run
    `strix auth login chatgpt` once in a terminal first.
  - **Claude Haiku 5.5 / Claude Sonnet 5.5** — `anthropic/claude-haiku-5-5`,
    `anthropic/claude-sonnet-5-5`, on JARVIS's Anthropic key (`data/anthropic.key` or
    `ANTHROPIC_API_KEY`). Anthropic refuses security-testing requests until your account passes
    its Cyber Verification Program, so these may be refused until then.

  Plus `strix.models` for other providers. A model that starts with `openrouter/` uses JARVIS's
  OpenRouter key (`data/openrouter.key` or `OPENROUTER_API_KEY`) first; `anthropic/` uses JARVIS's
  Anthropic key; `chatgpt/` needs none; any other model uses `LLM_API_KEY`. One scan can also use
  another model (`model_id`). The key goes to Strix in its environment only.
  `strix.max_budget_usd` (default 2) caps what one background scan may spend.
- **Results** stay in Strix's own `strix_runs` folder (default `data/strix/strix_runs`); the
  screen lists each run with its findings by severity, and **Report** shows the run's findings and
  full report right inside JARVIS (with a button to open the file itself).

## Out of scope — on purpose, for good

These act on **other people** or on **the airwaves**, so "your own use" doesn't
exist for them. The module never builds or runs them:

- **RF / WiFi jammers** or any deauth-as-denial-of-service.
- **People-OSINT / tracking** (holehe, toutatis, username/people scanners) — profiling a person.
- **Remote-access trojans / backdoors** (Stitch and the like).
- **Keystroke or screen eavesdropping / TEMPEST**.

WiFi tools are for *your own network only*, and the gate enforces it.

## WiFi hardware note

`airodump-ng`/`aircrack-ng` need a USB WiFi adapter that supports **monitor mode**
(e.g. an Atheros AR9271 or a Realtek RTL8812AU adapter), passed through to the VM
(VirtualBox Extension Pack + a USB filter). A built-in PC/laptop WiFi card usually
cannot do monitor mode inside a VM. The `wifi_*` tools exist and are gated; they
need that adapter to actually capture. This is the one piece of extra hardware the
lab wants — everything else is software.

### How the WiFi tools run as root

`wifi_scan` and `wifi_capture` call one root-owned helper inside the VM,
`/usr/local/sbin/jarvis-wifi` (`scripts/security_lab/jarvis-wifi`), which is the
only command in the VM's sudo rule. The helper enables monitor mode with
`airmon-ng`, runs a time-boxed `airodump-ng`, then restores the adapter. JARVIS
runs it as `sudo -n jarvis-wifi …` — one vetted command, no password, no TTY.

Earlier the tools ran `sudo timeout N airodump-ng …`, but the sudo rule only
listed the raw binaries, so `timeout` fell outside it and every run failed with
"a terminal is required to read the password". A VM provisioned before the helper
existed won't have it. Add it once, in two steps.

On Windows, in the JARVIS folder (PowerShell), copy the installer into the VM with
JARVIS's own key. The address and port are the ones in `security.vm` in
`config.yaml`; these are the installer's defaults:

```
scp -i data\security\kali_id_ed25519 -P 2222 scripts\security_lab\install_wifi_helper.sh jarvis@127.0.0.1:
```

Then in the VM's own window, logged in as your Kali user (JARVIS's `jarvis` user
cannot do this, by design):

```
sudo bash /home/jarvis/install_wifi_helper.sh
```

It installs the helper, replaces the old sudo rule with the one-command rule and
checks it with `visudo`. Running it again is harmless. It changes nothing about
which networks may be tested: that gate is on the Windows side.
