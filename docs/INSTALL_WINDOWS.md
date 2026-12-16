# Installing JARVIS on Windows, step by step

Takes about 30-60 minutes, mostly downloads. Do the steps in order.

**Shortcut:** `scripts\install.ps1` does all of this for you. It installs
Python, Git and uv with winget if they're missing, looks at your graphics card
and picks the engine (llama.cpp with Vulkan on AMD, Ollama on NVIDIA),
downloads the models, sets up voice and OpenViking memory, writes your
`config.yaml`, and puts **JARVIS** and **JARVIS (type)** shortcuts on your
desktop. After that, JARVIS starts its brain, embedding and memory servers by
itself whenever you open it. The manual steps below are the NVIDIA/Ollama
route by hand, and what to do if a step fails.

## 1. Python 3.12

1. Download Python 3.12 (64-bit) from https://www.python.org/downloads/windows/
2. In the installer, **tick "Add python.exe to PATH"**, then Install Now.
3. Open a new PowerShell window and check: `python --version` → `Python 3.12.x`

(3.12 is the safest version for the speech libraries.)

## 2. Ollama (runs the brain)

1. Download and install from https://ollama.com/download/windows
2. It starts in the background (llama icon in the system tray).
3. In PowerShell, download the brain model that fits your card
   (see [HARDWARE.md](HARDWARE.md)):
   ```powershell
   ollama pull qwen3.5:9b
   ```
4. Also pull the small embedding model OpenViking uses for memory search:
   ```powershell
   ollama pull qwen3-embedding:0.6b
   ```
5. Test: `ollama run qwen3.5:9b "Say hello like a butler"` (type `/bye` to leave).

## 3. Get the JARVIS code

Either `git clone <repo url>` (if we put it on GitHub), or download the folder
and put it somewhere simple, e.g. `C:\Users\<you>\jarvis`.

## 4. Install JARVIS

In PowerShell, inside the `jarvis` folder:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

This creates a private Python environment (`.venv`), installs everything
(core + voice), copies `config.example.yaml` to `config.yaml`, downloads the
British "Alan" voice, and runs a check.

Open `config.yaml` in Notepad and set `brain.local.model` to the model you
pulled in step 2.

## 5. OpenViking (long-term memory)

JARVIS works without this (it falls back to a simple local memory), but this
is what lets it learn you over time.

1. Install `uv` (a Python tool installer):
   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```
   Close and reopen PowerShell.
2. Install OpenViking and run its setup wizard:
   ```powershell
   uv tool install openviking --upgrade
   openviking-server init
   ```
   In the wizard choose **local Ollama** as the provider. For the language /
   vision model pick the same model as JARVIS (e.g. `qwen3.5:9b`); for the
   embedding model pick `qwen3-embedding:0.6b`. Keep it on this machine only
   (don't expose it to other machines).
3. Start the server and leave that window open:
   ```powershell
   openviking-server
   ```
   It listens on `http://127.0.0.1:1933`. (Once `config.yaml` lists it under
   `services:`, JARVIS starts it by itself.)
4. If the wizard gave you a **user** API key, store it for JARVIS:
   ```powershell
   setx OPENVIKING_API_KEY "paste-the-key-here"
   ```
   and open a new PowerShell window.

## 6. Check and run

```powershell
.\.venv\Scripts\python -m jarvis --check
```

You want green ticks for Ollama and `Memory backend: openviking`.
Then:

* `run_jarvis.bat`: text chat (press Enter on an empty line to talk)
* `run_jarvis_voice.bat`: hold **Right Ctrl** anywhere and speak

The first voice start downloads the Whisper speech model (~1.6 GB) once.

## If something goes wrong

| Problem | Fix |
|---|---|
| "My brain is offline" | Ollama isn't running: start it from the Start menu. Or the model name in `config.yaml` doesn't match `ollama list`. |
| Very slow answers | Model too big for your VRAM. Use a smaller model or lower `num_ctx` to 8192. |
| Speech recognition crashes mentioning cuBLAS / cuDNN | Run `.\.venv\Scripts\pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"`, or set `voice.stt.device: cpu` in `config.yaml` (uses the smaller model, still fine). |
| Push-to-talk key does nothing | Some games/apps swallow keys. Change `voice.push_to_talk_key` (e.g. `f9`). If needed, run the terminal as administrator. |
| It hears itself talking | Use headphones, or use push-to-talk instead of wake word. |
| `Memory backend: local` | OpenViking server isn't running (step 5.3), or the API key isn't set. |

## Start with Windows (optional)

Press Win+R, type `shell:startup`, Enter. Put a shortcut to
`run_jarvis_voice.bat` in that folder. JARVIS starts its servers by itself.
