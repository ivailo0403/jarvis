# JARVIS one-shot setup for Windows.
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1            (everything)
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -NoVoice   (skip speech)
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -SkipPrereqs (Python/Ollama already there)
param(
    [switch]$NoVoice,
    [switch]$SkipPrereqs,
    [switch]$SkipMemory,
    [string]$Model = "",
    [string]$Backend = ""   # ollama | llamacpp (auto: llamacpp on AMD, ollama otherwise)
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
function Step($t) { Write-Host "`n==> $t" -ForegroundColor Cyan }
function Have($cmd) { $null -ne (Get-Command $cmd -ErrorAction SilentlyContinue) }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}

# ---- 1. Prerequisites (winget) ---------------------------------------------
if (-not $SkipPrereqs) {
    if (-not (Have winget)) { throw "winget is missing. Install 'App Installer' from the Microsoft Store, then rerun." }
    if (-not (Have py) -and -not (Have python)) {
        Step "Installing Python 3.12"
        winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements --silent
        Refresh-Path
    }
    if (-not (Have ollama)) {
        Step "Installing Ollama"
        winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements --silent
        Refresh-Path
    }
    if (-not $SkipMemory -and -not (Have uv)) {
        Step "Installing uv (for OpenViking)"
        winget install -e --id astral-sh.uv --accept-package-agreements --accept-source-agreements --silent
        Refresh-Path
    }
}

# ---- 2. Look at the graphics card --------------------------------------------
$gpus = Get-CimInstance Win32_VideoController | Select-Object Name, AdapterRAM
$gpuNames = ($gpus | ForEach-Object { $_.Name }) -join ", "
$isNvidia = $gpuNames -match "NVIDIA"
$isAmd = $gpuNames -match "Radeon|AMD"
$vram = 0
if ($isNvidia -and (Have nvidia-smi)) {
    try { $vram = [int]((nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | Select-Object -First 1).Trim()) } catch {}
} else {
    # AdapterRAM caps at 4 GB; the registry has the real size.
    try {
        $q = Get-ItemProperty "HKLM:\SYSTEM\ControlSet001\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*" -ErrorAction SilentlyContinue |
            Where-Object { $_."HardwareInformation.qwMemorySize" } | Select-Object -First 1
        if ($q) { $vram = [int]([int64]$q."HardwareInformation.qwMemorySize" / 1MB) }
    } catch {}
}
Write-Host "GPU: $gpuNames  ($vram MB)"

# AMD cards (e.g. RX 5000 series) get llama.cpp with Vulkan: Ollama's AMD path is slow or unsupported there.
if (-not $Backend) { $Backend = if ($isAmd -and -not $isNvidia) { "llamacpp" } else { "ollama" } }
if (-not $Model) {
    if ($vram -ge 22000) { $Model = "qwen3.5:27b" } else { $Model = "qwen3.5:9b" }
    if ($vram -lt 7000) { Write-Host "Less than 8 GB of GPU memory found; answers will be slow." -ForegroundColor Yellow }
}
Write-Host "Brain: $Backend, model $Model"

# ---- 3. Models -------------------------------------------------------------
if ($Backend -eq "llamacpp") {
    Step "Installing llama.cpp (Vulkan build) for the AMD card"
    $dest = Join-Path $Root "tools\llama.cpp"
    if (-not (Test-Path (Join-Path $dest "llama-server.exe"))) {
        $rel = Invoke-RestMethod "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest" -Headers @{ "User-Agent" = "jarvis-installer" }
        $asset = $rel.assets | Where-Object { $_.name -match "bin-win-vulkan-x64\.zip$" } | Select-Object -First 1
        if (-not $asset) { throw "Couldn't find the Windows Vulkan build in the latest llama.cpp release." }
        $zip = Join-Path $env:TEMP $asset.name
        Invoke-WebRequest $asset.browser_download_url -OutFile $zip
        New-Item -ItemType Directory -Force $dest | Out-Null
        Expand-Archive $zip -DestinationPath $dest -Force
        $exe = Get-ChildItem $dest -Recurse -Filter llama-server.exe | Select-Object -First 1
        if ($exe.DirectoryName -ne $dest) { Get-ChildItem $exe.DirectoryName | Move-Item -Destination $dest -Force }
    }
    $gguf = if ($Model -eq "qwen3.5:27b") { "unsloth/Qwen3.5-27B-GGUF:Q4_K_M" } else { "unsloth/Qwen3.5-9B-GGUF:Q4_K_M" }
    Step "Downloading the brain ($gguf); this is ~6 GB and happens once"
    $env:LLAMA_CACHE = Join-Path $Root "models"
    # Start once in the background so the download happens now; start-brain.bat reuses the cache.
    $p = Start-Process (Join-Path $dest "llama-server.exe") -ArgumentList @("-hf", $gguf, "--no-mmproj", "--port", "8080", "-ngl", "99", "-c", "12288", "--jinja") -PassThru -WindowStyle Minimized
    $ok = $false
    for ($i = 0; $i -lt 360; $i++) {
        Start-Sleep 5
        try { if ((Invoke-WebRequest "http://127.0.0.1:8080/health" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200) { $ok = $true; break } } catch {}
        if ($p.HasExited) { break }
    }
    if (-not $ok) { Write-Host "The model server didn't come up; check the minimized llama-server window." -ForegroundColor Yellow }
    Set-Content (Join-Path $Root "scripts\start-brain.bat") -Encoding ASCII -Value @"
@echo off
title JARVIS brain (llama.cpp Vulkan) - keep open
set LLAMA_CACHE=%~dp0..\models
"%~dp0..\tools\llama.cpp\llama-server.exe" -hf $gguf --no-mmproj --host 127.0.0.1 --port 8080 -ngl 99 -c 12288 --jinja --alias jarvis
"@
}
if ((Have ollama) -or $Backend -eq "ollama") {
    if (-not (Get-Process ollama -ErrorAction SilentlyContinue)) {
        Start-Process "ollama" -ArgumentList "serve" -WindowStyle Hidden
        Start-Sleep 4
    }
    if ($Backend -eq "ollama") {
        Step "Downloading the brain ($Model)"
        ollama pull $Model
    }
    Step "Downloading the memory-search model (for OpenViking)"
    ollama pull qwen3-embedding:0.6b
}

# ---- 4. Python environment -------------------------------------------------
Step "Creating the Python environment (.venv)"
if (-not (Test-Path .venv)) {
    if (Have py) { py -3.12 -m venv .venv } else { python -m venv .venv }
}
$Py = Join-Path $Root ".venv\Scripts\python.exe"
& $Py -m pip install --upgrade pip
& $Py -m pip install -r requirements.txt
if (-not $NoVoice) {
    Step "Installing voice (speech recognition, voice, wake word)"
    & $Py -m pip install -r requirements-voice.txt
    if ($isNvidia) { & $Py -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*" }
}

# ---- 5. Config ---------------------------------------------------------------
if (-not (Test-Path config.yaml)) {
    Step "Writing config.yaml"
    $cfg = Get-Content config.example.yaml -Raw
    if ($Backend -eq "llamacpp") {
        $cfg = $cfg -replace "backend: ollama", "backend: openai" -replace "model: qwen3.5:9b", "model: jarvis"
    } else {
        $cfg = $cfg -replace "model: qwen3.5:9b", "model: $Model"
    }
    Set-Content config.yaml -Value $cfg -Encoding UTF8
}

# ---- 6. Voice files --------------------------------------------------------
if (-not $NoVoice) {
    Step "Downloading the JARVIS voice (Piper en_GB-alan-medium)"
    New-Item -ItemType Directory -Force voices | Out-Null
    & $Py -m piper_tts.download_voices en_GB-alan-medium --data-dir voices
    Step "Downloading the 'Hey Jarvis' wake word model"
    & $Py -c "from openwakeword.utils import download_models; download_models(['hey_jarvis'])"
}

# ---- 7. OpenViking -----------------------------------------------------------
if (-not $SkipMemory -and (Have uv)) {
    Step "Installing OpenViking (long-term memory)"
    uv tool install openviking --upgrade
    Write-Host "Next: run 'openviking-server init' once (choose local Ollama, model $Model, embedding qwen3-embedding:0.6b)," -ForegroundColor Yellow
    Write-Host "then scripts\start-memory.bat to start the memory server." -ForegroundColor Yellow
}

# ---- 8. Check ---------------------------------------------------------------
Step "Checking the setup"
& $Py -m jarvis --check
if ($Backend -eq "llamacpp") { Write-Host "`nStart the brain first with scripts\start-brain.bat (keep it open)." -ForegroundColor Green }
Write-Host "Done. Start JARVIS with run_jarvis.bat (text) or run_jarvis_voice.bat (voice)." -ForegroundColor Green
