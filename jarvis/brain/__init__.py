import os
from pathlib import Path

from .base import Brain, BrainError, BrainReply, ToolCall, ToolSpec


def _api_key(local: dict, cfg: dict) -> str:
    """Key for a local model server started with --api-key-file: config, env var, or data/llm.key."""
    if local.get("api_key"):
        return str(local["api_key"])
    if os.environ.get("JARVIS_LLM_KEY"):
        return os.environ["JARVIS_LLM_KEY"]
    from ..config import PROJECT_DIR

    data = Path(os.path.expanduser(cfg.get("paths", {}).get("data", "data")))
    key_file = (data if data.is_absolute() else PROJECT_DIR / data) / "llm.key"
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    return "none"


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
        )
    else:
        from .ollama import OllamaBrain

        primary = OllamaBrain(
            model=local.get("model", "qwen3.5:9b"),
            host=local.get("host", "http://localhost:11434"),
            options=local.get("options") or {},
            think=bool(local.get("think", False)),
        )
    cloud = None
    c = b.get("cloud") or {}
    if c.get("enabled"):
        from .claude import ClaudeBrain

        cloud = ClaudeBrain(model=c.get("model", "claude-sonnet-5-5"), max_tokens=int(c.get("max_tokens", 4096)))
    return primary, cloud


__all__ = ["Brain", "BrainError", "BrainReply", "ToolCall", "ToolSpec", "build_brains"]
