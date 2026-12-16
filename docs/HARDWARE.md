# What hardware JARVIS needs

The brain (the language model) runs on your graphics card. Its video memory
(VRAM) decides how smart a model you can run. Speech recognition also uses the
GPU when it can; the voice (Piper) runs fine on the CPU.

| Your PC | Brain model (`brain.local.model`) | How it feels |
|---|---|---|
| **No NVIDIA GPU** / under 6 GB VRAM | a small model on the CPU | Works, but slow (10-30 s per answer). Speech uses Whisper "small" on CPU. Treat as a demo. |
| **8 GB VRAM** (RTX 3060 Ti, 3070, 4060, 4060 Ti 8 GB) | `qwen3.5:9b`, set `num_ctx: 8192` | Usable daily assistant. Good at tool use, weaker at long reasoning. |
| **12-16 GB VRAM** (RTX 3060 12 GB, 4070, 4070 Ti, 4080, 5070 Ti) | `qwen3.5:9b` (fast) or `qwen3.5:35b-a3b` (smarter, part runs on CPU) | Recommended. Room for the model, speech and a longer memory window. |
| **24 GB+ VRAM** (RTX 3090, 4090, 5090) | `qwen3.5:27b` or `qwen3.5:35b-a3b` | Best local experience. |

### AMD Radeon RX 5000 series (e.g. RX 5700 XT 8 GB)

AMD's ROCm doesn't support these cards, and Ollama's Vulkan path is very slow
at reading prompts on them (about 40 tokens/s vs about 540 with llama.cpp on
the same card). So on AMD the installer sets up **llama.cpp's `llama-server`
with Vulkan** instead and points JARVIS at it (`brain.local.backend: openai`).
Expect roughly 50 tokens/s with Qwen3.5 9B at Q4_K_M, which is comfortable.
Speech recognition runs on the CPU (a 6-core like the i5-12400F handles
Whisper "small" fine).

Also:

* **RAM:** 16 GB minimum, 32 GB recommended (needed if part of a bigger model
  spills to the CPU).
* **Disk:** about 25 GB free on an SSD (models 6-20 GB, speech models ~2 GB,
  OpenViking data grows slowly).
* **Microphone:** any headset or USB mic. A headset stops JARVIS hearing itself.
* **GPU brand:** NVIDIA is the safe choice. Ollama supports some AMD Radeon
  cards on Windows, but speech recognition will run on the CPU.
* **Windows 10 or 11**, 64-bit, with an up-to-date NVIDIA driver.

Honest expectation: even the best local model is noticeably less capable than
a top cloud model at complex multi-step reasoning. That's why the brain is
swappable: you can send hard questions to Claude with `/cloud` while
everyday control stays local and private.

To find your GPU: press Ctrl+Shift+Esc → Performance → GPU. The name is at the
top right and "Dedicated GPU memory" is your VRAM.
