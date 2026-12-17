# Installs the programs behind JARVIS's Workshop, Upscale, OBS, Music, OpenSCAD and Sync screens (winget, per machine).
# Each is skipped when it is already there. Run from the JARVIS folder:  powershell -ExecutionPolicy Bypass -File scripts\media\install_media.ps1
# Optional: -Audiobooks also clones ebook2audiobook into %USERPROFILE%\ebook2audiobook (its own first run downloads its models).
param([switch]$Audiobooks)
$ErrorActionPreference = "Continue"
$pkgs = @(
  @{ id = "Upscayl.Upscayl";         what = "Upscayl (AI upscaling, Vulkan: works on AMD)" },
  @{ id = "OBSProject.OBSStudio";    what = "OBS Studio (record and stream)" },
  @{ id = "pear-devs.pear-desktop";  what = "Pear Desktop (YouTube Music app)"; alt = "th-ch.YouTubeMusic" },
  @{ id = "OpenSCAD.OpenSCAD";       what = "OpenSCAD (parts as code)" },
  @{ id = "Rclone.Rclone";           what = "rclone (cloud drives)" },
  @{ id = "Syncthing.Syncthing";     what = "Syncthing (folders in sync between your devices)" }
)
foreach ($p in $pkgs) {
  $ids = @($p.id) + @($p.alt | Where-Object { $_ })
  $have = $ids | Where-Object { winget list -e --id $_ 2>$null | Select-String -SimpleMatch $_ }
  if ($have) { Write-Host "OK   $($p.what) is already installed"; continue }
  Write-Host "ADD  $($p.what)"
  foreach ($id in $ids) {  # Pear Desktop is still listed under its old id (th-ch.YouTubeMusic) in some winget sources
    if (winget show -e --id $id 2>$null | Select-String -SimpleMatch $id) {
      winget install -e --id $id --accept-package-agreements --accept-source-agreements --silent
      break
    }
  }
}
if ($Audiobooks) {
  $dir = Join-Path $env:USERPROFILE "ebook2audiobook"
  if (Test-Path (Join-Path $dir "app.py")) { Write-Host "OK   ebook2audiobook is already in $dir" }
  else { git clone --depth 1 https://github.com/DrewThomasson/ebook2audiobook.git $dir }
  Write-Host "ebook2audiobook: its first run (ebook2audiobook.cmd) sets up its own Python and models; that takes a while."
}
Write-Host ""
Write-Host "Your steps (logins and switches only you can do):"
Write-Host " - OBS: Tools > WebSocket Server Settings > Enable WebSocket server (JARVIS reads the password itself)."
Write-Host " - Pear Desktop: Plugins > API Server: turn it on (authorization 'No authorization', or accept JARVIS's pop-up once)."
Write-Host " - rclone: run 'rclone config' once per cloud drive (your login in the browser)."
Write-Host " - Syncthing: start it once (it opens http://127.0.0.1:8384) and add your phone or other PC."
