"""System info and memory tools."""

from __future__ import annotations

import datetime as dt
import platform

from .registry import Registry, Tool, ToolContext, params


GIB = 1024 ** 3


def get_time(ctx: ToolContext) -> str:
    now = dt.datetime.now()
    return now.strftime("%A %d %B %Y, %H:%M")


def system_status(ctx: ToolContext) -> str:
    import psutil

    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(str(ctx.workspace.anchor or "/"))
    lines = [
        f"OS: {platform.system()} {platform.release()}",
        f"CPU: {psutil.cpu_percent(interval=0.5):.0f}% used, {psutil.cpu_count()} threads",
        # Windows counts in GiB but calls it GB; match it so numbers agree with Task Manager.
        f"RAM: {vm.used / GIB:.1f} of {vm.total / GIB:.1f} GB used ({vm.available / GIB:.1f} GB free)",
        f"Disk {ctx.workspace.anchor or '/'}: {disk.free / GIB:.0f} GB free of {disk.total / GIB:.0f} GB",
    ]
    bat = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
    if bat:
        lines.append(f"Battery: {bat.percent:.0f}%{' (charging)' if bat.power_plugged else ''}")
    return "\n".join(lines)


def remember(ctx: ToolContext, fact: str) -> str:
    ctx.memory.remember(fact)
    return f"Saved to long-term memory: {fact}"


def recall(ctx: ToolContext, query: str) -> str:
    hits = ctx.memory.recall(query, limit=8)
    return "\n".join(f"- {h}" for h in hits) or "Nothing relevant in memory."


def register(reg: Registry) -> None:
    reg.add(Tool("get_time", "Current local date and time.", params([]), get_time,
                 describe=lambda a: "Check the time"))
    reg.add(Tool("system_status", "CPU, RAM, disk and battery status of this PC.", params([]), system_status,
                 describe=lambda a: "Check this PC's processor, memory and disk"))
    reg.add(Tool("remember", "Save a lasting fact about the user or their preferences to long-term memory.",
                 params(["fact"], fact={"type": "string"}), remember,
                 describe=lambda a: f"Remember: {a['fact']}"))
    reg.add(Tool("recall", "Search long-term memory for anything relevant to a query.",
                 params(["query"], query={"type": "string"}), recall,
                 describe=lambda a: f"Search memory for: {a['query']}"))
