from .guard import Guard
from .registry import Registry, Risk, Tool, ToolContext


NEWER = ("contacts", "mail", "messages", "business", "phone", "workshop", "upscayl", "obs", "music", "audiobooks", "openscad",
         "sketch", "sync", "security", "motion", "recolour", "planner", "strix", "defense", "bulgaria", "eye")
# Each module with its own Apps screen; status(ctx) feeds the screen (GET /api/x/<name>).
SCREEN_MODULES = ("workshop", "upscayl", "obs", "music", "audiobooks", "openscad", "sketch", "sync", "motion", "strix", "defense",
                  "eye")


def build_registry(cfg: dict) -> Registry:
    from . import apps, browser, control, files, shell, system, video, wordle

    reg = Registry()
    tcfg = cfg.get("tools") or {}
    enabled = set(tcfg.get("enabled") or ["files", "apps", "shell", "control", "system", "browser", "cad", "video", "reminders", "briefing", "rules", "documents", "store"])
    # Modules added after 17 Dec 2026 are on unless listed in tools.disabled, so a config.yaml that
    # carries its own copy of the old enabled list still gets them.
    enabled |= set(NEWER) - set(tcfg.get("disabled") or [])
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
    if "planner" in enabled:
        from .. import planner

        planner.register(reg)
    if "documents" in enabled:
        from . import documents

        documents.register(reg)
    if "store" in enabled:
        from . import store

        store.register(reg)
    if "contacts" in enabled:
        from .. import contacts

        contacts.register(reg)
    if "mail" in enabled:
        from . import mail

        mail.register(reg)
    if "messages" in enabled:
        from . import messages

        messages.register(reg)
    if "phone" in enabled:
        from . import phone

        phone.register(reg)
    if "business" in enabled:
        from . import business

        business.register(reg)
    for name in SCREEN_MODULES:
        if name in enabled:
            import importlib

            importlib.import_module(f".{name}", __name__).register(reg)
    if "briefing" in enabled:
        from . import briefing

        briefing.register(reg)
    if "bulgaria" in enabled:  # earthquakes, air quality and fires in Bulgaria from public data
        from . import bulgaria

        bulgaria.register(reg)
    if (cfg.get("pictures") or {}).get("command"):  # only once picture making is set up on this PC
        from . import draw

        draw.register(reg)
    if "recolour" in enabled:  # deterministic recolour of part of a photo; no graphics card needed
        from . import recolour

        recolour.register(reg)
    if "cad" in enabled:  # Blender / FreeCAD tools appear once the programs are installed
        from . import cad

        cad.register(reg, cfg)
    if "security" in enabled:  # the ethical-hacking lab (its own Apps screen). Tools refuse until the Kali VM is set up.
        from . import security

        security.register(reg)
    servers = list((cfg.get("mcp") or {}).get("servers") or [])
    if "eye" in enabled:  # Jarvis Eye's tools, once it is installed next to JARVIS (tools/eye.py)
        from . import eye

        servers = eye.servers(cfg)
    if servers:  # plug-ins from MCP servers
        from . import mcp_client

        reg.mcp = mcp_client.register(reg, {**cfg, "mcp": {**(cfg.get("mcp") or {}), "servers": servers}})
    if "browser_open" in reg.tools:
        reg.tools.pop("open_url", None)  # one way to open a site, so the model can't pick the blind one
    return reg


__all__ = ["Guard", "Registry", "Risk", "Tool", "ToolContext", "build_registry"]
