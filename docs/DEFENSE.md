# Defense: who is knocking on this PC

**Apps → Defense** on the dashboard shows whether anyone is probing or attacking this PC, with the other
side's IP address, country, city, internet provider and hostname. You can also just ask JARVIS:
"is anyone targeting me?" (the `intrusion_report` tool).

It is read-only. JARVIS watches and, if you ask, blocks an address in the Windows firewall. He never
acts against the other side.

## What it shows

| Card | Where it comes from |
|------|---------------------|
| Status (All quiet / Nothing serious / Worth a look / Act now) | the most serious thing in the last 24 hours |
| Where they come from (world map) and By country | the addresses below, looked up at ipinfo.io |
| Events per hour | blocked packets, failed sign-ins and threats, hour by hour |
| Who's knocking | one line per address and kind, newest first, with Block / Unblock |
| Programs talking to the internet | live connections out of this PC, by program |
| Open doors | programs listening for the network (not only for this PC) |
| Blocked by you | the addresses you blocked from here |

**Info** on any warning opens everything JARVIS has on it: what it means and what to do; every record
behind it (each dropped packet, each failed sign-in with the account and how, each Sigma hit with all its
event fields such as command line, parent program, user, hashes and target file or registry key, each bait
read, each Maltrail or Suricata hit); the other side's address (place, network owner, reverse DNS, ports
tried, other warnings from it, whether it is blocked, links to AbuseIPDB, VirusTotal, GreyNoise, Shodan and
Talos); every program involved (path, size, SHA-256, signature, unusual folder, and if it runs now its
command line, user, parent chain and connections); files, registry keys and accounts touched; what Guard
did; and a timeline of everything with the same address or programs ten minutes either side. *Copy all*
and *Save* give the lot as JSON. It is gathered on this PC only; the lookup sites see an address or a file
hash only if you open their link (files are never uploaded). The newest five hits of each Sigma rule keep
every event field; older ones keep a summary.

How things are judged:

- **Port scan** (medium): one address tried 10 or more different ports within 2 minutes, and the firewall
  dropped them. A single blocked packet is "low" and hidden unless you press *Show everything*.
- **Password guessing** (high): 5 or more failed sign-ins from one address within 10 minutes
  (Security log, event 4625). A failed sign-in from the internet is medium; from your own network, low.
- **Threat** (high): something Microsoft Defender found, and whether it removed it.
- **Connection in from outside** (medium): something on the internet is connected to a program that
  listens on this PC.
- **Unusual outgoing** (medium): a program running from a temp or download folder, or using a port that
  remote-control tools like (4444, 1337, 31337, ...), is talking to the internet. Outgoing traffic is
  often the real sign that something got in.

## What it can and can't see

Your router sits in front of the PC. Most internet scanners hit the router and never reach the PC, so
this screen mostly shows your own network, sign-ins on this PC, Defender, and what goes out. Attacks on
the router itself need the router's own logs (later: the router can send them to JARVIS by syslog).

## Alerts

While the dashboard runs, JARVIS checks every minute. Something new at *medium* or above comes as a
message in the chat, a Windows notification, and a Telegram message to your paired phones (once per
address and kind every 6 hours). `defense.alert: high` makes it quieter; `defense.watch: false` turns it off.

## One-time setup (as administrator)

```
powershell -ExecutionPolicy Bypass -File scripts\defense\setup_defense.ps1
```

It turns on the firewall's log of blocked connections (into `C:\ProgramData\JarvisDefense`), adds a
small scheduled task, *JARVIS firewall log access*, that runs as SYSTEM at start-up and every 5 minutes and
gives your account read access to the log file (the firewall gives the file administrator-only permissions
whenever it creates it; if granting is ever refused, the task copies the log into `readable\` instead), adds your account to *Event Log Readers* so failed sign-ins can be read, and makes
sure Windows records failed sign-ins. Sign out and back in once afterwards. Until then the screen says
which parts it can't see yet. Defender and live connections work without it.

## Deep watch: catching a careful intruder

The cards above catch noisy attacks. Someone who knows what they are doing gets in quietly (a phishing link,
a stolen password), uses Windows' own tools and wipes logs. A second admin script adds what catches that (it runs the basic setup first, so it is the only one you need):

```
powershell -ExecutionPolicy Bypass -File scripts\defense\setup_deep_defense.ps1
```

| Piece | What it does |
|-------|--------------|
| **Sysmon** (Microsoft Sysinternals, config: Olaf Hartong's sysmon-modular release, SwiftOnSecurity's as a fallback) | records every program start with its command line, network connections, autostart and driver changes. The download is checked for Microsoft's signature |
| **Hayabusa** (Yamato Security) with the **Sigma** rules | every 10 minutes JARVIS copies the newest events out of the logs (`wevtutil`, no admin needed) and Hayabusa runs thousands of Sigma rules over them: encoded PowerShell, credential theft from LSASS, new scheduled tasks and services, lateral movement and more. Each hit shows with its ATT&CK tactic in **Attacker behaviour**. To keep alarms real: only medium and above (`defense.hunt_min_level`), Hayabusa's generic "(Sysmon Alert)" rules are left out (`defense.hunt_ignore`), and the rules that already fire in the first hunt (a day of this PC's normal life plus the setup) become the baseline: still listed, marked normal, never pushed as alerts. A rule that fires for the first time later alerts at its own level |
| **PowerShell script logging** | the text of every script that runs (event 4104), so a hidden script is still readable |
| **Mark normal / Dismiss** | a Sigma hit you checked (signed vendor software, say) gets *Mark normal*: that rule from that one program stops alerting and stays listed; the same rule from any other program still alerts. Windows' own shells and launchers (cmd.exe, PowerShell, rundll32 and the like) are used by attackers too, so they are marked together with the program that started them (`cmd.exe <- claude.exe`), never on their own. *Dismiss* on any alarm in *Who's knocking* lowers it until it happens again. Both ask you first and can be undone |
| **Bait files** | `Passwords.kdbx`, `bank-logins.txt`, `crypto-wallet-backup.txt` in Documents and on the Desktop, with fake contents. Windows records every read; any read by a program other than the antivirus, search indexer, OneDrive or JARVIS itself is a high alert at once. Don't open them yourself |
| **Tamper alarms** | erased Security/System logs (events 1102, 104), Sysmon stopped, Defender real-time protection off: each is a high alert |
| **Copies off this PC** | every alert goes to your Telegram at once, and is also appended to `JarvisDefense\alerts-<date>.jsonl` in your OneDrive folder (`defense.offsite_folder`: `auto`, a folder path, or empty for none). Wiping this PC afterwards doesn't erase what was already sent |

Honest limits: a skilled intruder who gets administrator rights can switch these off, but switching them off is
itself recorded and alerted before it takes effect. A network-wide view (every device in the house) still needs
a small always-on box running Suricata and Zeek.

## Privacy

Everything stays on this PC under `data/security/defense/` (git-ignored). Internet addresses, and only
those, are sent to ipinfo.io for the country and provider; the answers are kept for a week. Local
addresses never leave the PC. `defense.ip_lookup: false` turns the lookups off (then there is no map).
A free ipinfo token in `defense.ipinfo_token` raises the lookup limit.

## Blocking

*Block* on a line (or "block that address") asks you first, then Windows shows its own admin prompt.
It adds two firewall rules, `JARVIS block <ip> in` and `... out`. *Unblock* removes them.

## Guard mode: when an attack is real

Guard mode defends this PC; it never touches the other side. Two steps:

- **Guard** starts by itself on a new *high* alarm (a bait file opened, logs erased, Sysmon or Defender
  switched off, a high Sigma rule, password guessing, a Defender threat). It blocks the attacker's internet
  address (the same `JARVIS block <ip>` rules as the Block button), resets that address's open connections,
  freezes (suspends) the program the alarm names, and tells you in the chat and on Telegram. Windows' own
  processes and the security tools are never frozen, nor is JARVIS itself. Port scans don't start it: the
  firewall already drops them. Marked-normal and dismissed alarms don't either.
- **Lockdown** happens only when you say so: `/lockdown` on Telegram, *Lock down* on the Defense screen, or
  asking JARVIS. Every internet address in and out is blocked except Telegram's (so your phone still reaches
  JARVIS), your DNS servers and your home network; open internet connections are reset; the screen locks.

`/calm` (or *Back to watching*) ends Guard mode when the alarm was you; what was blocked or frozen stays until
you undo it. *All clear* lifts a lockdown and *End it* / *Resume* deal with a frozen program; those three only
work on the PC itself and Windows asks for admin each time. That is on purpose: anything running as you, an
intruder too, could otherwise lift them. `/allclear` on Telegram explains this instead of acting.

`defense.guard`: `auto` (default), `manual` (Guard only when you ask), or `off`.

One-time setup, in PowerShell as administrator (setup_deep_defense.ps1 also runs it):

    powershell -ExecutionPolicy Bypass -File scripts\defense\setup_guard_mode.ps1

It installs a small helper, `C:\ProgramData\JarvisDefense\guard\guard.ps1`, that only administrators may
change, and a task, *JARVIS Guard*, that Windows runs as SYSTEM when JARVIS writes one Application-log event
(source `JarvisGuard`, event 7700) and every 2 minutes. JARVIS only drops a request file in `guard\requests`;
the helper knows two fixed actions (guard, lockdown), checks every address and process id, and never undoes
anything. What it did is in `guard\log.txt` and under *What the helper did* on the Defense screen.
Telegram's address list comes from core.telegram.org at setup (a built-in copy is the fallback) plus a DNS
look-up of api.telegram.org at lockdown time.

Limits: a third-party firewall that replaces Windows' own ignores these rules; open IPv6 connections can't be
reset (new ones are blocked); a lockdown also cuts the cloud brain, so JARVIS answers with the local model.

## Network watch: Maltrail and Suricata

Both show up in *Who's knocking* and in the alerts; a *high* hit starts Guard mode like any other high alarm.
When this PC is talking to the flagged address at that moment, the program doing it is named (and Guard can
freeze it).

### Maltrail, on this PC

[Maltrail](https://github.com/stamparm/maltrail) checks this PC's traffic against public lists of known-bad
addresses and domains (malware command servers, phishing, crypto-miners, known attackers) plus a few
heuristics. Hits appear as *Known-bad address (Maltrail)*: high for malware, ransomware and known adversaries,
medium for malware-distribution and suspicious sites, low for mass scanners and reputation lists.

Setup, once, in PowerShell as administrator:

    powershell -ExecutionPolicy Bypass -File scripts\defense\setup_maltrail.ps1

It needs **Npcap** (the capture driver Wireshark uses). If it's missing the script opens npcap.com: install it
with *WinPcap API-compatible mode* ticked and run the script again. The script runs Maltrail's own Windows
installer, version 3.6 (3.7's Windows sensor crashes loading any trail list over 4 MB; `-Version latest` once that is fixed) (it checks the sensor's checksum and starts it at boot as SYSTEM, task
*Maltrail sensor*), sets a 64 MB capture buffer so it stays light next to the local AI model (roughly 150 to
250 MB in all, most of it the trail list), and adds a daily task, *JARVIS Maltrail trails*, that downloads the
current trail list and checks its published checksum. Maltrail's own updater is switched off because it would
need a Python that runs as SYSTEM. Its hits are in `C:\ProgramData\Maltrail\logs` (`defense.maltrail_logs`
to change). Maltrail only sees this PC's own traffic; for the whole home it would run on the sensor box below.

### Suricata, on a sensor box (needs hardware)

[Suricata](https://suricata.io) is a full network intrusion-detection system (here with the free Emerging
Threats Open rules). Running it on this PC would cost about 1 GB of RAM and still only see this PC; its real
job is watching the whole home network, which needs:

1. **An always-on box** with two network ports, running Debian, Ubuntu or Kali: a small mini PC with 8 GB of
   RAM is plenty (or the always-on server from the upgrade plan).
2. **A way for it to see the traffic**: a managed switch with *port mirroring* between the router and the rest
   of the network (many cheap "easy smart" switches can), mirroring the router's port to the box's second port.
   A plain switch or the router's own ports won't do: the box would only see its own traffic.

Then, on the box as root:

    sudo sh scripts/defense/sensor/setup_sensor.sh --iface <mirror port> --pc-key "<the PC's public key>"

It installs Suricata with the ET Open rules (refreshed daily), copies only the alerts into
`/var/log/suricata/alerts.json`, and makes a user `jarvis-reader` whose key can do exactly one thing: read the
end of that file. On the PC, make the key once (`ssh-keygen -t ed25519 -f data\security\sensor_id_ed25519 -N ""`,
give the box the `.pub` file) and set `defense.suricata_ssh: "jarvis-reader@<box address>"`. JARVIS reads the
alerts once a minute. If the box writes `eve.json` to a shared folder instead, point `defense.suricata_eve` at it.
Until then the Defense screen shows Suricata as *needs a sensor box*.
