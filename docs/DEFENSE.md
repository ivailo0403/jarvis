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

It turns on the firewall's log of blocked connections (into `C:\ProgramData\JarvisDefense`, which your
account may read), adds your account to *Event Log Readers* so failed sign-ins can be read, and makes
sure Windows records failed sign-ins. Sign out and back in once afterwards. Until then the screen says
which parts it can't see yet. Defender and live connections work without it.

## Privacy

Everything stays on this PC under `data/security/defense/` (git-ignored). Internet addresses, and only
those, are sent to ipinfo.io for the country and provider; the answers are kept for a week. Local
addresses never leave the PC. `defense.ip_lookup: false` turns the lookups off (then there is no map).
A free ipinfo token in `defense.ipinfo_token` raises the lookup limit.

## Blocking

*Block* on a line (or "block that address") asks you first, then Windows shows its own admin prompt.
It adds two firewall rules, `JARVIS block <ip> in` and `... out`. *Unblock* removes them.
