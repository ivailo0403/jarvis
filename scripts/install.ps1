# JARVIS one-shot setup for Windows. Safe to run again: it skips whatever is already done.
#
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1                 everything
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -NoVoice        skip speech
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -SkipPrereqs    Python etc. already there
#   ... -Backend llamacpp|ollama   force the brain engine (default: llamacpp on AMD, ollama otherwise)
#   ... -UserName "Alex"         what JARVIS calls you
param(
    [switch]$NoVoice,
    [switch]$SkipPrereqs,
    [switch]$SkipMemory,
    [string]$Model = "",
    [string]$Backend = "",
    [string]$UserName = ""
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # makes Invoke-WebRequest much faster
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Step($t) { Write-Host "`n==> $t" -ForegroundColor Cyan }
function Have($cmd) { $null -ne (Get-Command $cmd -ErrorAction SilentlyContinue) }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
function Fwd($p) { return ($p -replace '\\', '/') }
# Windows PowerShell 5.1's Set-Content -Encoding UTF8 adds a BOM, which breaks JSON readers.
function Write-NoBom($path, $text) { [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding $false)) }
function Download($url, $out) {
    if (Test-Path $out) { return }
    Write-Host "Downloading $(Split-Path $out -Leaf) ..."
    Invoke-WebRequest $url -OutFile "$out.part" -UseBasicParsing
    Move-Item "$out.part" $out -Force
}

# ---- 1. Prerequisites (winget) ---------------------------------------------
if (-not $SkipPrereqs) {
    if (-not (Have winget)) { throw "winget is missing. Install 'App Installer' from the Microsoft Store, then rerun." }
    $hasPy312 = $false
    if (Have py) { $hasPy312 = (py -0 2>$null | Select-String "3\.12") -ne $null }
    if (-not $hasPy312) {
        Step "Installing Python 3.12"
        winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements --silent
        Refresh-Path
    }
    if (-not (Have git)) {
        Step "Installing Git"
        winget install -e --id Git.Git --accept-package-agreements --accept-source-agreements --silent
        Refresh-Path
    }
    if (-not $SkipMemory -and -not (Have uv)) {
        Step "Installing uv (for OpenViking)"
        winget install -e --id astral-sh.uv --accept-package-agreements --accept-source-agreements --silent
        Refresh-Path
    }
}

# ---- 2. Look at the graphics card --------------------------------------------
$gpuNames = (Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }) -join ", "
$isNvidia = $gpuNames -match "NVIDIA"
$isAmd = $gpuNames -match "Radeon|AMD"
$vram = 0
if ($isNvidia -and (Have nvidia-smi)) {
    try { $vram = [int]((nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | Select-Object -First 1).Trim()) } catch {}
} else {
    # Win32_VideoController.AdapterRAM caps at 4 GB; the registry has the real size.
    try {
        $sizes = Get-ItemProperty "HKLM:\SYSTEM\ControlSet001\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*" -ErrorAction SilentlyContinue |
            ForEach-Object { $_."HardwareInformation.qwMemorySize" } | Where-Object { $_ }
        if ($sizes) { $vram = [int](([int64]($sizes | Measure-Object -Maximum).Maximum) / 1MB) }
    } catch {}
}
Write-Host "GPU: $gpuNames  ($vram MB)"
if (-not $Backend) { $Backend = if ($isAmd -and -not $isNvidia) { "llamacpp" } else { "ollama" } }
if (-not $Model) { $Model = if ($vram -ge 22000) { "qwen3.5:27b" } else { "qwen3.5:9b" } }
if ($vram -lt 7000) { Write-Host "Less than 8 GB of GPU memory found; answers will be slow." -ForegroundColor Yellow }
Write-Host "Brain engine: $Backend, model $Model"

$Data = Join-Path $Root "data"
$Models = Join-Path $Root "models"
New-Item -ItemType Directory -Force $Data, $Models | Out-Null

# A random key so only JARVIS (and its memory server) can use the local model servers.
$KeyFile = Join-Path $Data "llm.key"
if (-not (Test-Path $KeyFile)) {
    $bytes = New-Object byte[] 24
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    Set-Content $KeyFile (-join ($bytes | ForEach-Object { $_.ToString("x2") })) -NoNewline -Encoding ASCII
}
$Key = (Get-Content $KeyFile -Raw).Trim()

# ---- 3. Brain ------------------------------------------------------------------
if ($Backend -eq "llamacpp") {
    Step "llama.cpp (Vulkan build) for the AMD card"
    $Llama = Join-Path $Root "tools\llama.cpp"
    if (-not (Test-Path (Join-Path $Llama "llama-server.exe"))) {
        $rel = Invoke-RestMethod "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest" -Headers @{ "User-Agent" = "jarvis-installer" }
        $asset = $rel.assets | Where-Object { $_.name -match "bin-win-vulkan-x64\.zip$" } | Select-Object -First 1
        if (-not $asset) { throw "No Windows Vulkan build in llama.cpp release $($rel.tag_name)." }
        $zip = Join-Path $env:TEMP $asset.name
        Invoke-WebRequest $asset.browser_download_url -OutFile $zip -UseBasicParsing
        New-Item -ItemType Directory -Force $Llama | Out-Null
        Expand-Archive $zip -DestinationPath $Llama -Force
        $exe = Get-ChildItem $Llama -Recurse -Filter llama-server.exe | Select-Object -First 1
        if ($exe.DirectoryName -ne $Llama) { Get-ChildItem $exe.DirectoryName | Move-Item -Destination $Llama -Force }
    }

    Step "Brain model and memory-search model (about 6 GB, once)"
    $chatFile = if ($Model -eq "qwen3.5:27b") { "Qwen3.5-27B-Q4_K_M.gguf" } else { "Qwen3.5-9B-Q4_K_M.gguf" }
    $chatRepo = if ($Model -eq "qwen3.5:27b") { "unsloth/Qwen3.5-27B-GGUF" } else { "unsloth/Qwen3.5-9B-GGUF" }
    $found = Get-ChildItem $Models -Recurse -Filter "*$chatFile" -ErrorAction SilentlyContinue | Select-Object -First 1
    $ChatPath = if ($found) { $found.FullName } else { Join-Path $Models $chatFile }
    Download "https://huggingface.co/$chatRepo/resolve/main/$chatFile" $ChatPath
    $EmbedPath = Join-Path $Models "Qwen3-Embedding-0.6B-Q8_0.gguf"
    Download "https://huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF/resolve/main/Qwen3-Embedding-0.6B-Q8_0.gguf" $EmbedPath
} else {
    if (-not (Have ollama)) {
        Step "Installing Ollama"
        winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements --silent
        Refresh-Path
    }
    if (-not (Get-Process ollama -ErrorAction SilentlyContinue)) {
        Start-Process "ollama" -ArgumentList "serve" -WindowStyle Hidden
        Start-Sleep 4
    }
    Step "Brain model ($Model) and memory-search model"
    ollama pull $Model
    ollama pull qwen3-embedding:0.6b
}

# ---- 4. Python environment -------------------------------------------------
Step "Python environment (.venv)"
if (-not (Test-Path .venv)) {
    if (Have py) { py -3.12 -m venv .venv } else { python -m venv .venv }
}
$Py = Join-Path $Root ".venv\Scripts\python.exe"
& $Py -m pip install --upgrade pip --quiet
& $Py -m pip install -r requirements.txt --quiet
# Browser control uses your installed Chrome; without it, download Playwright's own Chromium.
$chrome = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe", "HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe" | Where-Object { Test-Path $_ }
if (-not $chrome) { & $Py -m playwright install chromium }
if (-not $NoVoice) {
    & $Py -m pip install -r requirements-voice.txt --quiet
    if ($isNvidia) { & $Py -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*" --quiet }
}

# ---- 5. Voice files ----------------------------------------------------------
if (-not $NoVoice) {
    Step "Voice (Piper en_GB-alan-medium), wake word, speech recognition model"
    New-Item -ItemType Directory -Force voices | Out-Null
    if (-not (Test-Path "voices\en_GB-alan-medium.onnx")) { & $Py -m piper_tts.download_voices en_GB-alan-medium --data-dir voices }
    & $Py -c "from openwakeword.utils import download_models; download_models(['hey_jarvis'])"
    $stt = if ($isNvidia) { "large-v3-turbo" } else { "small" }
    & $Py -c "from faster_whisper import WhisperModel; WhisperModel('$stt', device='cpu', compute_type='int8'); print('speech model ready')"
}

# ---- 6. OpenViking (long-term memory) ------------------------------------------
$OvExe = ""
$OvConf = Join-Path $HOME ".openviking\ov.conf"
if (-not $SkipMemory -and (Have uv)) {
    Step "OpenViking (long-term memory)"
    uv tool install openviking --upgrade
    Refresh-Path
    $cmd = Get-Command openviking-server -ErrorAction SilentlyContinue
    $OvExe = if ($cmd) { $cmd.Source } else { Join-Path $HOME ".local\bin\openviking-server.exe" }
    if ($Backend -eq "llamacpp" -and -not (Test-Path $OvConf)) {
        New-Item -ItemType Directory -Force (Split-Path $OvConf) | Out-Null
        $ovData = Fwd (Join-Path $HOME ".openviking\data")
        $ovJson = @"
{
  "server": {
    "host": "127.0.0.1",
    "port": 1933,
    "auth_mode": "dev",
    "cors_origins": [],
    "agent_evolution": { "enabled": true },
    "user_config_defaults": {
      "memory_policy": { "memory_types": ["profile", "preferences", "events", "entities", "experiences"] }
    }
  },
  "storage": { "workspace": "$ovData" },
  "embedding": {
    "max_concurrent": 2,
    "max_input_tokens": 2048,
    "dense": {
      "provider": "openai",
      "api_base": "http://127.0.0.1:8081/v1",
      "api_key": "$Key",
      "model": "embed",
      "dimension": 1024,
      "encoding_format": "float"
    }
  },
  "vlm": {
    "provider": "openai",
    "api_base": "http://127.0.0.1:8080/v1",
    "api_key": "$Key",
    "model": "jarvis",
    "max_concurrent": 1,
    "timeout": 600,
    "temperature": 0.2,
    "extra_request_body": { "chat_template_kwargs": { "enable_thinking": false } }
  },
  "memory": {
    "extraction_enabled": true,
    "session_skill_extraction_enabled": true,
    "link_enabled": true
  }
}
"@
        Write-NoBom $OvConf $ovJson
    } elseif ($Backend -ne "llamacpp" -and -not (Test-Path $OvConf)) {
        Write-Host "Run 'openviking-server init' once and choose mode 2 (recommended local, Ollama)." -ForegroundColor Yellow
    }
}

# ---- 7. config.yaml ------------------------------------------------------------
if (-not (Test-Path config.yaml)) {
    Step "Writing config.yaml"
    if (-not $UserName) { $UserName = "Sir" }
    $stt = if ($isNvidia) { "large-v3-turbo" } else { "small" }
    $sttDev = if ($isNvidia) { "auto" } else { "cpu" }
    if ($Backend -eq "llamacpp") {
        $chatRel = Fwd ($ChatPath.Substring($Root.Length + 1))
        $embedRel = Fwd ($EmbedPath.Substring($Root.Length + 1))
        $ov = Fwd $OvExe
        $ovc = Fwd $OvConf
        $brain = @"
brain:
  local:
    backend: openai
    base_url: http://127.0.0.1:8080/v1
    model: jarvis
    options: { temperature: 0.4 }

services:
  - name: brain
    health: http://127.0.0.1:8080/health
    startup_timeout: 300
    command: ["{root}/tools/llama.cpp/llama-server.exe", "-m", "{root}/$chatRel", "--host", "127.0.0.1",
              "--port", "8080", "-ngl", "99", "-c", "16384", "-np", "2", "--kv-unified", "--cache-ram", "1024",
              "--load-mode", "none", "--jinja", "--alias", "jarvis", "--api-key-file", "{data}/llm.key"]
  - name: embed
    health: http://127.0.0.1:8081/health
    command: ["{root}/tools/llama.cpp/llama-server.exe", "-m", "{root}/$embedRel", "--embedding",
              "--pooling", "last", "--host", "127.0.0.1", "--port", "8081", "-ngl", "0", "-c", "2048",
              "-ub", "2048", "--alias", "embed", "--api-key-file", "{data}/llm.key"]
  - name: memory
    health: http://127.0.0.1:1933/health
    startup_timeout: 300
    command: ["$ov", "--config", "$ovc"]
"@
    } else {
        $ov = Fwd $OvExe
        $brain = @"
brain:
  local:
    backend: ollama
    model: $Model

services:
  - name: memory
    health: http://127.0.0.1:1933/health
    startup_timeout: 300
    command: ["$ov"]
"@
    }
    $cfgText = @"
# Your JARVIS settings (not in git). See config.example.yaml for every option.
user:
  name: $UserName

$brain

memory:
  backend: openviking
  url: http://127.0.0.1:1933

voice:
  stt: { model: $stt, device: $sttDev, language: en }
  tts: { enabled: true, voice: en_GB-alan-medium, voices_dir: voices }
  push_to_talk_key: right ctrl
"@
    Write-NoBom (Join-Path $Root "config.yaml") $cfgText
}

# ---- 8. Desktop shortcuts --------------------------------------------------------
Step "Desktop shortcuts"
$shell = New-Object -ComObject WScript.Shell
$desk = [Environment]::GetFolderPath("Desktop")
$lnk = $shell.CreateShortcut((Join-Path $desk "JARVIS.lnk"))   # the dashboard
$lnk.TargetPath = Join-Path $Root ".venv\Scripts\pythonw.exe"
$lnk.Arguments = "-m jarvis.dashboard"
$lnk.WorkingDirectory = $Root
$lnk.IconLocation = Join-Path $Root "jarvis\dashboard\static\jarvis.ico"
$lnk.Save()
$lnk = $shell.CreateShortcut((Join-Path $desk "JARVIS (type).lnk"))
$lnk.TargetPath = Join-Path $Root "run_jarvis.bat"
$lnk.WorkingDirectory = $Root
$lnk.Save()

# ---- 9. Check -------------------------------------------------------------------
Step "Starting everything and checking"
& $Py -m jarvis --check
Write-Host "`nDone. Double-click 'JARVIS' on your desktop (hold Right Ctrl to talk), or 'JARVIS (type)'." -ForegroundColor Green
