# Installs Docker Desktop, which runs JARVIS's business apps (Odoo, Twenty, Akaunting, Chatwoot,
# listmonk, Mautic, Postiz, n8n) on this PC. Official package from winget (Docker Inc.).
#
#   powershell -ExecutionPolicy Bypass -File scripts\business\install_docker.ps1 [-LimitMemory 6]
#
# Windows asks you to allow the install (admin), and may want a restart for WSL 2.
# The first time Docker Desktop opens, it shows its terms: that click is yours.
# -LimitMemory N caps the memory all apps together may use (GB), in %UserProfile%\.wslconfig.
param([int]$LimitMemory = 0)
$ErrorActionPreference = "Stop"

$exe = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
if (Test-Path $exe) {
    Write-Host "Docker Desktop is already installed."
} else {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget isn't available. Install 'App Installer' from the Microsoft Store, or get Docker Desktop from https://www.docker.com/products/docker-desktop/"
    }
    Write-Host "Installing Docker Desktop (about 600 MB)..."
    winget install --exact --id Docker.DockerDesktop --source winget
    if ($LASTEXITCODE -ne 0) { throw "winget couldn't install Docker Desktop (exit code $LASTEXITCODE)." }
}

if ($LimitMemory -gt 0) {
    $cfg = Join-Path $env:USERPROFILE ".wslconfig"
    if (Test-Path $cfg) {
        Copy-Item $cfg "$cfg.before-jarvis" -Force
        $text = Get-Content $cfg -Raw
        if ($text -match "(?m)^memory=") { $text = $text -replace "(?m)^memory=.*$", "memory=${LimitMemory}GB" }
        elseif ($text -match "(?m)^\[wsl2\]") { $text = $text -replace "(?m)^\[wsl2\]", "[wsl2]`r`nmemory=${LimitMemory}GB" }
        else { $text += "`r`n[wsl2]`r`nmemory=${LimitMemory}GB`r`n" }
        Set-Content $cfg $text -Encoding ASCII
    } else {
        Set-Content $cfg "[wsl2]`r`nmemory=${LimitMemory}GB`r`n" -Encoding ASCII
    }
    Write-Host "Docker's apps may use at most $LimitMemory GB together (in $cfg). It applies after 'wsl --shutdown' or a restart."
}

Write-Host ""
Write-Host "Next:"
Write-Host " 1. If Windows asked for a restart, restart."
Write-Host " 2. Open Docker Desktop once from the Start menu and accept its terms (your click)."
Write-Host " 3. Optional: Docker Desktop > Settings > General > untick 'Start Docker Desktop when you sign in'."
Write-Host "    JARVIS starts it by itself when you start a business app."
Write-Host " 4. Then use JARVIS > Apps > Business."
