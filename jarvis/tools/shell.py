"""Shell tool: run a PowerShell command (bash on Linux/macOS).

Runs without asking. Three kinds of command ask first: ones that delete or uninstall
something, ones that run code fetched from the internet or hidden from view (a web page
could try to plant one), and ones that change the PC's security settings or what starts by
itself (SENSITIVE). The guard's hard blocks, and its "ask after outside content" rule,
apply on top of this.
"""

from __future__ import annotations

import re
import subprocess

from .registry import Registry, Risk, Tool, ToolContext, params

MAX_OUT = 6000

# Deleting or uninstalling something.
DELETES = re.compile(
    r"\b(remove-\w+|ri|rm|rmdir|rd|del|erase|clear-(content|item|recyclebin)|uninstall\S*"
    r"|reg(\.exe)?\s+delete|sc(\.exe)?\s+delete|diskpart)\b|(\.|::)delete\("
    r"|\brobocopy\b.*\s/(mir|purge)\b", re.I)
# Running code that came from the internet, or that can't be read: download-and-run, text run as
# code, encoded commands, and programs or scripts started from the Downloads folder.
FETCHED = re.compile(
    r"\b(invoke-expression|iex|downloadstring)\b|-e(nc|ncodedcommand|c)?\s+[a-z0-9+/=]{16,}"
    r"|downloads[\\/][^\s'\"|;]*\.(exe|msi|msp|bat|cmd|ps1|vbs|js|jse|wsf|hta|scr|jar|lnk|reg)\b", re.I)
GETS = re.compile(r"\b(iwr|invoke-webrequest|irm|invoke-restmethod|curl|wget|start-bitstransfer|downloadfile)\b", re.I)
RUNS = re.compile(r"\b(start-process|saps|msiexec|rundll32|cmd\s+/c)\b|&\s*[\"'$]|\.(exe|msi|ps1|bat|cmd)\b", re.I)


# Changing how the PC defends itself or what starts by itself: firewall, antivirus, autostart entries,
# scheduled tasks, services, accounts, script policy, remote access, and tools malware borrows to fetch
# or run code. These always ask (also when typed into a window with type_text).
SENSITIVE = re.compile(
    r"\bnetsh\b.*\b(advfirewall|firewall|portproxy)\b.*\b(set|add|delete|reset|import)\b|\b(new|set|remove|disable|enable)-netfirewall\w*"
    r"|\b(add|set|remove)-mppreference\b"
    r"|\breg(\.exe)?\s+(add|import|load|restore)\b|\b(new|set)-itemproperty\b.*\b(run|runonce|winlogon|policies|image file execution)\b"
    r"|\bschtasks\b.*/(create|change)\b|\b(register|set)-scheduledtask\b"
    r"|\b(new|set)-service\b|\bsc(\.exe)?\s+(create|config|failure)\b"
    r"|\bnet(\.exe)?\s+(user|localgroup|share)\b.*(/add|/active|/delete|\s\S+\s+\S)|\b(new|set|add|enable)-local(user|groupmember)\b"
    r"|\bset-executionpolicy\b|\benable-psremoting\b|\bwinrm\b|\bset-item\b.*\bwsman:"
    r"|\b(set|new)-smbshare\b|\bset-smbserverconfiguration\b|\benable-windowsoptionalfeature\b"
    r"|\bfdenytsconnections\b|\bmanage-bde\b.*-(off|disable|protectors\s+-delete)|\bsuspend-bitlocker\b|\bdisable-bitlocker\b"
    r"|\bicacls\b|\btakeown\b|\battrib\b.*\+[hs]\b"
    r"|\b(mshta|regsvr32|bitsadmin|cscript|wscript|installutil|msbuild)\b|\bcertutil\b.*-(urlcache|decode|encode)"
    r"|\bwmic\b.*(\bcall\s+create\b|/node:)"
    r"|start menu[\\/]programs[\\/]startup|\$profile\b|[\\/]\.ssh[\\/]|drivers[\\/]etc[\\/]hosts", re.I)


# Uploading: sending a file or text to another computer. After a web page or email, this is how injected
# text would steal something, so the guard asks first then (guard.py).
SENDS = re.compile(
    r"-method\s+['\"]?(post|put|patch)\b|-infile\b|-body\b|\buploadfile|\buploadstring|\buploaddata"
    r"|\bcurl(\.exe)?\b.*\s((?-i:-[dFT])|--data\S*|--form|--upload-file|-x\s*['\"]?(post|put))\b"
    r"|\bwget\b.*--post-|\bsend-mailmessage\b|\b(scp|sftp|ftp|tftp)(\.exe)?\s|\bnc(at)?(\.exe)?\s+\S+\s+\d+"
    r"|\bnet\.sockets\.tcpclient\b|\bresolve-dnsname\b.*\$", re.I)


def sends_out(cmd: str) -> bool:
    """True when a command uploads a file or data to another computer (see SENDS)."""
    return bool(SENDS.search(cmd or ""))


def sensitive(cmd: str) -> bool:
    """True when a command changes the PC's security settings or autostart (see SENSITIVE)."""
    return bool(SENSITIVE.search(cmd or ""))


def _risk(a: dict, ctx: ToolContext) -> Risk:
    cmd = str(a.get("command", ""))
    fetched = FETCHED.search(cmd) or (GETS.search(cmd) and RUNS.search(cmd))
    return Risk.CONFIRM if DELETES.search(cmd) or fetched or sensitive(cmd) else Risk.SAFE


def run_shell(ctx: ToolContext, command: str, timeout: int = 60) -> str:
    if ctx.is_windows:
        argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
    else:
        argv = ["bash", "-lc", command]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=min(int(timeout), 600),
                           cwd=str(ctx.workspace), encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return f"Timed out after {timeout}s."
    out = (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr else "")
    if len(out) > MAX_OUT:
        out = out[:MAX_OUT] + "\n...[truncated]"
    return f"exit code {r.returncode}\n{out}".strip()


def register(reg: Registry) -> None:
    reg.add(Tool("run_shell",
                 "Run a PowerShell command on this PC and return its output. Use for anything the other tools can't do.",
                 params(["command"], command={"type": "string"}, timeout={"type": "integer", "description": "seconds"}),
                 run_shell, risk_fn=_risk, never_auto=True,
                 describe=lambda a: f"Run shell command:\n    {a['command']}"))
