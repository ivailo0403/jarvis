<#
  install_kali_vm.ps1  -  set up the ethical-hacking lab for JARVIS (Windows host).

  What it does, in order:
    1. Checks VirtualBox is installed (installs it with winget if you allow).
    2. Downloads the OFFICIAL Kali Linux VirtualBox image and verifies its SHA256
       against Kali's own SHA256SUMS file (no unverified binaries are ever run).
    3. Imports the VM, gives it a private host-only network plus NAT with an SSH
       port forward (127.0.0.1:2222 -> VM:22), 4 GB RAM and 2 CPUs.
    4. Makes an SSH key pair for JARVIS in ..\..\data\security and leaves the
       public key in that folder so provision_kali.sh can install it.
    5. Starts the VM headless and tells you the next step.

  Run it from an ordinary PowerShell (it will ask to elevate only if it must):
      powershell -ExecutionPolicy Bypass -File scripts\security_lab\install_kali_vm.ps1

  Nothing here touches Windows itself or any network; the VM is isolated. Installing
  VirtualBox and downloading the image are the only steps that need your go-ahead.
#>

[CmdletBinding()]
param(
  [string]$VmName   = "JARVIS-Kali-Lab",
  [int]   $MemoryMB = 4096,
  [int]   $Cpus     = 2,
  [int]   $SshPort  = 2222,
  # The Kali prebuilt-VM download directory. Pinned to "current"; override to pin a release.
  [string]$KaliBase = "https://cdimage.kali.org/current",
  [string]$WorkDir  = "$env:USERPROFILE\JARVIS-Kali"
)

$ErrorActionPreference = "Stop"
function Say($m){ Write-Host "==> $m" -ForegroundColor Cyan }
function Warn($m){ Write-Host "!!  $m" -ForegroundColor Yellow }

$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$DataSec  = Join-Path $RepoRoot "data\security"
New-Item -ItemType Directory -Force -Path $DataSec, $WorkDir | Out-Null

# ---- 1. VirtualBox ----------------------------------------------------------
$vbox = "${env:ProgramFiles}\Oracle\VirtualBox\VBoxManage.exe"
if (-not (Test-Path $vbox)) {
  Warn "VirtualBox is not installed."
  $ans = Read-Host "Install Oracle VirtualBox now with winget? (y/n)"
  if ($ans -eq "y") {
    winget install --id Oracle.VirtualBox -e --accept-source-agreements --accept-package-agreements
  } else {
    throw "VirtualBox is required. Install it, then run this script again."
  }
}
if (-not (Test-Path $vbox)) { throw "VBoxManage not found after install; open a new terminal and retry." }
Say "Using $vbox"

# ---- 2. Download + verify the official Kali VirtualBox image -----------------
Say "Finding the current Kali VirtualBox image..."
$sumsUrl = "$KaliBase/SHA256SUMS"
$sums = (Invoke-WebRequest -Uri $sumsUrl -UseBasicParsing).Content
# The server sends SHA256SUMS as a binary type, so Content can be a byte[]: decode it.
if ($sums -is [byte[]]) { $sums = [Text.Encoding]::UTF8.GetString($sums) }
# pick the 7z VirtualBox image line (amd64)
$line = ($sums -split "`r?`n") | Where-Object { $_ -match "virtualbox-amd64\.7z$" } | Select-Object -First 1
if (-not $line) { throw "Could not find a VirtualBox image in $sumsUrl . Check $KaliBase in a browser." }
$parts = $line -split "\s+"
$wantHash = $parts[0]
$fileName = $parts[1]
$url = "$KaliBase/$fileName"
$archive = Join-Path $WorkDir $fileName

if (-not (Test-Path $archive)) {
  Say "Downloading $fileName (this is several GB) ..."
  # curl.exe (built into Windows 10+) is far faster than Invoke-WebRequest and can resume.
  if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
    curl.exe -L --fail --retry 5 -C - -o "$archive" "$url"
    if ($LASTEXITCODE -ne 0) { throw "Download failed (curl exit $LASTEXITCODE). Run the script again to resume." }
  } else {
    Invoke-WebRequest -Uri $url -OutFile $archive
  }
} else { Say "Archive already downloaded: $archive" }

Say "Verifying SHA256 against Kali's SHA256SUMS ..."
$gotHash = (Get-FileHash -Algorithm SHA256 -Path $archive).Hash.ToLower()
if ($gotHash -ne $wantHash.ToLower()) {
  throw "SHA256 MISMATCH. Expected $wantHash got $gotHash. Delete $archive and retry; do not use this file."
}
Say "Checksum OK."

# ---- 3. Extract + import -----------------------------------------------------
$sevenZip = "${env:ProgramFiles}\7-Zip\7z.exe"
if (-not (Test-Path $sevenZip)) {
  Warn "7-Zip not found; installing with winget."
  winget install --id 7zip.7zip -e --accept-source-agreements --accept-package-agreements
}
if ((& $vbox list vms) -match [regex]::Escape($VmName)) {
  Warn "A VM named $VmName already exists; skipping extract + import. Delete it in VirtualBox to re-import."
} else {
  Say "Extracting the image ..."
  & $sevenZip x -y -o"$WorkDir" "$archive" | Out-Null
  $vbox_image = Get-ChildItem -Path $WorkDir -Recurse -Include *.vbox,*.ova | Select-Object -First 1
  if (-not $vbox_image) { throw "No .vbox/.ova found after extraction in $WorkDir." }
  Say "Registering the VM ..."
  if ($vbox_image.Extension -eq ".ova") {
    & $vbox import "$($vbox_image.FullName)" --vsys 0 --vmname $VmName
  } else {
    & $vbox registervm "$($vbox_image.FullName)"
    & $vbox modifyvm (Split-Path $vbox_image.BaseName -Leaf) --name $VmName 2>$null
  }
}

# ---- 4. Network + resources (NAT with an SSH forward; host-only for the lab) -
Say "Configuring isolation and SSH forward 127.0.0.1:$SshPort -> VM:22 ..."
& $vbox modifyvm $VmName --memory $MemoryMB --cpus $Cpus
& $vbox modifyvm $VmName --nic1 nat
# No old rule on a fresh VM: VBoxManage then writes to stderr, which PowerShell 5 would treat as fatal.
try { & $vbox modifyvm $VmName --natpf1 "delete ssh" 2>$null } catch { }
& $vbox modifyvm $VmName --natpf1 "ssh,tcp,127.0.0.1,$SshPort,,22"
# a second, host-only adapter is the "lab network" you scan (your own machines live here)
# (On Windows these are "VirtualBox Host-Only Ethernet Adapter", on Linux/macOS "vboxnetN".)
if (-not ((& $vbox list hostonlyifs) -match "^Name:")) { try { & $vbox hostonlyif create | Out-Null } catch { Warn "Could not create a host-only adapter: $_" } }
$hostonly = ((& $vbox list hostonlyifs) -split "`r?`n" | Where-Object { $_ -match "^Name:" } | Select-Object -First 1) -replace "^Name:\s+",""
if ($hostonly) { & $vbox modifyvm $VmName --nic2 hostonly --hostonlyadapter2 "$($hostonly.Trim())" }

# ---- 5. SSH key for JARVIS ---------------------------------------------------
$key = Join-Path $DataSec "kali_id_ed25519"
if (-not (Test-Path $key)) {
  Say "Making an SSH key for JARVIS ..."
  ssh-keygen -t ed25519 -N '""' -f $key -C "jarvis-kali-lab" | Out-Null
}
Say "Public key is $key.pub"

& $vbox startvm $VmName --type headless

Write-Host ""
Say "VM '$VmName' is starting."
Write-Host @"
NEXT (one-time, inside the VM the first time):
  1. In the VirtualBox window log in (default Kali user/pass: kali / kali) and run:
       sudo bash /media/.../provision_kali.sh   (or copy provision_kali.sh in and run it)
     Paste this public key when it asks, or put it in /home/jarvis/.ssh/authorized_keys:
"@
Get-Content "$key.pub"
Write-Host @"
  2. Then from Windows test:  ssh -i "$key" -p $SshPort jarvis@127.0.0.1 "echo ok"
  3. In config.yaml, fill in the vm block (the security tools are already on):
       security:
         vm: { host: 127.0.0.1, port: $SshPort, user: jarvis, key: data/security/kali_id_ed25519 }
     (Setting security.vm.host is what turns the lab on. To hide it, add "security" to tools.disabled.)
  4. In JARVIS, or on the dashboard (Apps > Security lab): "check the lab" -> lab_status lists the tools.

WiFi note: airodump/aircrack need a USB WiFi adapter that supports monitor mode,
passed through to the VM (VirtualBox Extension Pack + USB filter). The built-in
laptop/PC WiFi usually cannot do monitor mode inside a VM. See README.md.
"@
