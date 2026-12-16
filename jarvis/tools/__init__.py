from .guard import Guard
from .registry import Registry, Risk, Tool, ToolContext


def build_registry(cfg: dict) -> Registry:
    from . import apps, control, files, shell, system

    reg = Registry()
    enabled = set((cfg.get("tools") or {}).get("enabled") or ["files", "apps", "shell", "control", "system"])
    for name, mod in (("system", system), ("files", files), ("apps", apps), ("shell", shell), ("control", control)):
        if name in enabled:
            mod.register(reg)
    return reg


__all__ = ["Guard", "Registry", "Risk", "Tool", "ToolContext", "build_registry"]
