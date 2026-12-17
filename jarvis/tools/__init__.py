from .guard import Guard
from .registry import Registry, Risk, Tool, ToolContext


def build_registry(cfg: dict) -> Registry:
    from . import apps, browser, control, files, shell, system, video, wordle

    reg = Registry()
    enabled = set((cfg.get("tools") or {}).get("enabled") or ["files", "apps", "shell", "control", "system", "browser", "cad", "video", "reminders", "briefing", "rules", "documents", "store"])
    for name, mod in (("system", system), ("files", files), ("apps", apps), ("shell", shell), ("control", control),
                      ("browser", browser), ("browser", wordle), ("video", video)):
        if name in enabled:
            mod.register(reg)
    if "reminders" in enabled:
        from .. import reminders

        reminders.register(reg)
    if "rules" in enabled:
        from .. import rules

        rules.register(reg)
    if "documents" in enabled:
        from . import documents

        documents.register(reg)
    if "store" in enabled:
        from . import store

        store.register(reg)
    if "briefing" in enabled:
        from . import briefing

        briefing.register(reg)
    if (cfg.get("pictures") or {}).get("command"):  # only once picture making is set up on this PC
        from . import draw

        draw.register(reg)
    if "cad" in enabled:  # Blender / FreeCAD tools appear once the programs are installed
        from . import cad

        cad.register(reg, cfg)
    if "security" in enabled and (cfg.get("security") or {}).get("enabled"):  # the ethical-hacking lab, once the Kali VM is set up
        from . import security

        security.register(reg)
    if (cfg.get("mcp") or {}).get("servers"):  # plug-ins from MCP servers
        from . import mcp_client

        reg.mcp = mcp_client.register(reg, cfg)
    if "browser_open" in reg.tools:
        reg.tools.pop("open_url", None)  # one way to open a site, so the model can't pick the blind one
    return reg


__all__ = ["Guard", "Registry", "Risk", "Tool", "ToolContext", "build_registry"]
