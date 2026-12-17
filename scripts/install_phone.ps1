# Installs JARVIS's phone line: Pipecat and its parts (requirements-phone.txt) into JARVIS's .venv,
# and cloudflared (Cloudflare's free tunnel, no account) into tools\cloudflared.
#
#   powershell -ExecutionPolicy Bypass -File scripts\install_phone.ps1
#
# Nothing here needs admin rights. The Twilio account, number and keys are yours to add (Apps > Phone line).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "JARVIS's .venv isn't there: run scripts\install.ps1 first." }

Write-Host "Installing Pipecat and the phone parts..."
& $py -m pip install -r (Join-Path $root "requirements-phone.txt")
if ($LASTEXITCODE -ne 0) { throw "pip failed." }

$dir = Join-Path $root "tools\cloudflared"
$exe = Join-Path $dir "cloudflared.exe"
if (Test-Path $exe) {
    Write-Host "cloudflared is already there."
} else {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $url = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
    Write-Host "Downloading cloudflared from Cloudflare's GitHub releases..."
    Invoke-WebRequest -Uri $url -OutFile $exe -UseBasicParsing
    $sig = Get-AuthenticodeSignature $exe
    if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "Cloudflare") {
        Remove-Item $exe -Force
        throw "cloudflared's signature isn't Cloudflare's ($($sig.Status)); it was removed."
    }
}
& $exe --version
Write-Host "Done. Restart JARVIS, then open Apps > Phone line."
