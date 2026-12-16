from .base import Brain, BrainError, BrainReply, ToolCall, ToolSpec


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
