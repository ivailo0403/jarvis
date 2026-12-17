# Installs what JARVIS's Motion screen (motion_make / HyperFrames) needs: Node.js 22+, FFmpeg, and the
# HyperFrames CLI. Official packages from winget, then npm. Run from the JARVIS folder:
#   powershell -ExecutionPolicy Bypass -File scripts\media\install_motion.ps1
$ErrorActionPreference = "Continue"
$pkgs = @(
  @{ id = "OpenJS.NodeJS";  what = "Node.js (22+, runs HyperFrames)" },
  @{ id = "Gyan.FFmpeg";    what = "FFmpeg (encodes the frames to MP4)" }
)
foreach ($p in $pkgs) {
  $have = winget list -e --id $p.id 2>$null | Select-String -SimpleMatch $p.id
  if ($have) { Write-Host "OK   $($p.what) is already installed"; continue }
  Write-Host "ADD  $($p.what)"
  winget install -e --id $p.id --accept-package-agreements --accept-source-agreements --silent
}
# npm/node land on PATH only in a new shell, so find npm for this run.
$npm = (Get-Command npm -ErrorAction SilentlyContinue).Source
if (-not $npm) {
  $nodeDir = Join-Path $env:ProgramFiles "nodejs"
  if (Test-Path (Join-Path $nodeDir "npm.cmd")) { $npm = Join-Path $nodeDir "npm.cmd" }
}
if ($npm) {
  Write-Host "ADD  HyperFrames CLI (npm install -g hyperframes)"
  & $npm install -g hyperframes
} else {
  Write-Host "Node is installed but npm isn't on PATH yet. Open a NEW terminal and run:  npm install -g hyperframes"
}
Write-Host ""
Write-Host "Done. JARVIS sees these after its next restart. The first render downloads a headless Chrome once."
