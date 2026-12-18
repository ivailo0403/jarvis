import os
from pathlib import Path

from .base import Brain, BrainError, BrainReply, ToolCall, ToolSpec


def _api_key(local: dict, cfg: dict) -> str:
    """Key for a local model server started with --api-key-file: config, env var, or data/llm.key."""
    if local.get("api_key"):
        return str(local["api_key"])
    if os.environ.get("JARVIS_LLM_KEY"):
        return os.environ["JARVIS_LLM_KEY"]
    key_file = _data_dir(cfg) / "llm.key"
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    return "none"


def _data_dir(cfg: dict) -> Path:
    from ..config import PROJECT_DIR

    data = Path(os.path.expanduser(cfg.get("paths", {}).get("data", "data")))
    return data if data.is_absolute() else PROJECT_DIR / data


def build_brains(cfg: dict) -> tuple[Brain, Brain | None]:
    """Return (local brain, cloud brain or None) from the `brain` config section.

    brain.local.backend:
      ollama  - Ollama (best on NVIDIA cards)
      openai  - any OpenAI-compatible server, e.g. llama.cpp llama-server with Vulkan (best on AMD RX 5000)
    """
    b = cfg.get("brain", {})
    local = b.get("local", {})
    backend = local.get("backend", "ollama")
    if backend == "openai":
        from .openai_compat import OpenAICompatBrain

        primary = OpenAICompatBrain(
            base_url=local.get("base_url", "http://127.0.0.1:8080/v1"),
            model=local.get("model", "jarvis"),
            api_key=_api_key(local, cfg),
            options=local.get("options") or {},
            think=bool(local.get("think", False)),
            vision=bool(local.get("vision", False)),
        )
    else:
        from .ollama import OllamaBrain

        primary = OllamaBrain(
            model=local.get("model", "qwen3.5:9b"),
            host=local.get("host", "http://localhost:11434"),
            options=local.get("options") or {},
            think=bool(local.get("think", False)),
        )
    # The Claude brain is always there to switch to; it does nothing until it is picked and signed in.
    from .claude import ClaudeBrain

    c = b.get("cloud") or {}
    cloud = ClaudeBrain(model=c.get("model", "claude-opus-5-5"), max_tokens=int(c.get("max_tokens", 16000)),
                        effort=c.get("effort", "medium"), key_file=_data_dir(cfg) / "anthropic.key",
                        tool_search=bool(c.get("tool_search", True)))
    return primary, cloud


def build_openrouter(cfg: dict):
    """The OpenRouter brain (openrouter.py), or None with brain.openrouter.enabled: false. Like Claude it does
    nothing until one of its models is picked on the dashboard and it has a key."""
    o = (cfg.get("brain") or {}).get("openrouter") or {}
    if not o.get("enabled", True):
        return None
    from .openrouter import DEFAULT_MODEL, OpenRouterBrain

    return OpenRouterBrain(model=str(o.get("model") or DEFAULT_MODEL), key_file=_data_dir(cfg) / "openrouter.key",
                           max_tokens=int(o.get("max_tokens") or 16000), effort=str(o.get("effort") or ""),
                           tool_tokens=int(o.get("tool_tokens") or 24000), provider=o.get("provider") or {},
                           models=o.get("models") or {})


__all__ = ["Brain", "BrainError", "BrainReply", "ToolCall", "ToolSpec", "build_brains", "build_openrouter"]
