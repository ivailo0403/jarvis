# Deep defense for JARVIS's Defense screen: catch a careful intruder, not only a noisy one.
# Run in PowerShell as administrator (it runs setup_defense.ps1 first, so this one command does both):
#   powershell -ExecutionPolicy Bypass -File scripts\defense\setup_deep_defense.ps1
# Running it again updates Sysmon's config and Hayabusa's rules; it is otherwise harmless.
#
#   1. Sysmon (Microsoft Sysinternals) records every program start, network connection, autostart change,
#      driver load and more. Config: sysmon-modular by Olaf Hartong (balanced, widely used).
#   2. Hayabusa (Yamato Security) runs thousands of Sigma rules over those logs. JARVIS runs it every 10 minutes.
#   3. PowerShell script logging: the text of every PowerShell script that runs (event 4104).
#   4. Bait files: three files nobody has a reason to open. Reading one is recorded (audit), and JARVIS
#      alerts at once. The contents are fake.
# Nothing here sends anything anywhere. Downloads: download.sysinternals.com, raw.githubusercontent.com, github.com.
param([string]$User = $env:USERNAME, [switch]$NoBait)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Host "Run this in PowerShell opened with 'Run as administrator'." -ForegroundColor Red; exit 1 }
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$root = 'C:\ProgramData\JarvisDefense'
New-Item -ItemType Directory -Force $root | Out-Null
# Runs a program and returns its output as text. Windows PowerShell turns anything a program writes to stderr
# (Sysmon prints its banner there) into an error, which 'Stop' would make fatal; here it is just text.
# The exit code stays in $LASTEXITCODE.
function Invoke-Native([string]$Exe, [string[]]$ArgList) {
  $ErrorActionPreference = 'Continue'
  & $Exe @ArgList 2>&1 | ForEach-Object { "$_" }
}

# The basic setup first (firewall log, its read access, Event Log Readers). Running it again is harmless.
& (Join-Path $PSScriptRoot 'setup_defense.ps1') -User $User -Inner
$ErrorActionPreference = 'Stop'
$tmp = Join-Path $env:TEMP ("jarvis-defense-" + [guid]::NewGuid())
New-Item -ItemType Directory -Force $tmp | Out-Null

# ---- 1. Sysmon ----------------------------------------------------------------------------------
Invoke-WebRequest 'https://download.sysinternals.com/files/Sysmon.zip' -OutFile "$tmp\Sysmon.zip" -UseBasicParsing
Expand-Archive "$tmp\Sysmon.zip" "$tmp\sysmon" -Force
$exe = "$tmp\sysmon\Sysmon64.exe"
$sig = Get-AuthenticodeSignature $exe
if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') {
  Write-Host "Sysmon64.exe isn't signed by Microsoft; stopping." -ForegroundColor Red; exit 1 }
# sysmon-modular publishes its ready-made configs as release files (no longer in the repository itself).
$cfgUrl = 'https://github.com/olafhartong/sysmon-modular/releases/latest/download'
try {
  Invoke-WebRequest "$cfgUrl/sysmonconfig.xml" -OutFile "$root\sysmonconfig.xml" -UseBasicParsing
  try {   # the release's SHA256SUMS, when it lists the file
    $sums = (Invoke-WebRequest "$cfgUrl/SHA256SUMS" -UseBasicParsing).Content
    $text = if ($sums -is [byte[]]) { [Text.Encoding]::UTF8.GetString($sums) } else { [string]$sums }
    $line = $text -split "`n" | Where-Object { $_ -match '^([0-9a-fA-F]{64})\s+\*?(\S+/)?sysmonconfig\.xml\s*$' } | Select-Object -First 1
    if ($line -and ($line -match '^([0-9a-fA-F]{64})')) {
      if ((Get-FileHash "$root\sysmonconfig.xml" -Algorithm SHA256).Hash -ne $Matches[1].ToUpper()) {
        Write-Host "The Sysmon config download is damaged; stopping." -ForegroundColor Red; exit 1 }
    }
  } catch { }
  Write-Host "Sysmon config: sysmon-modular (balanced)" -ForegroundColor Green
} catch {
  # Fallback: SwiftOnSecurity's config, the one sysmon-modular grew out of
  Invoke-WebRequest 'https://raw.githubusercontent.com/SwiftOnSecurity/sysmon-config/master/sysmonconfig-export.xml' -OutFile "$root\sysmonconfig.xml" -UseBasicParsing
  Write-Host "Sysmon config: SwiftOnSecurity (sysmon-modular's download wasn't available)" -ForegroundColor Yellow
}
[xml](Get-Content "$root\sysmonconfig.xml" -Raw) | Out-Null   # must be valid XML
Copy-Item $exe "$root\Sysmon64.exe" -Force
if (Get-Service Sysmon64 -ErrorAction SilentlyContinue) {
  $out = Invoke-Native "$root\Sysmon64.exe" @("-c", "$root\sysmonconfig.xml")
  if ($LASTEXITCODE) { Write-Host "Sysmon refused the config:" -ForegroundColor Red; $out | Select-Object -Last 5 | Write-Host; exit 1 }
  Write-Host "Sysmon: config updated" -ForegroundColor Green
} else {
  $out = Invoke-Native "$root\Sysmon64.exe" @("-accepteula", "-i", "$root\sysmonconfig.xml")
  if ($LASTEXITCODE -or -not (Get-Service Sysmon64 -ErrorAction SilentlyContinue)) {
    Write-Host "Sysmon didn't install:" -ForegroundColor Red; $out | Select-Object -Last 5 | Write-Host; exit 1 }
  Write-Host "Sysmon: installed and running" -ForegroundColor Green
}

# ---- 2. Hayabusa (Sigma rules) ------------------------------------------------------------------
$rel = Invoke-RestMethod 'https://api.github.com/repos/Yamato-Security/hayabusa/releases/latest' -UseBasicParsing
$asset = $rel.assets | Where-Object { $_.name -match 'win-x64\.zip$' -and $_.name -notmatch 'live-response' } | Select-Object -First 1
if (-not $asset) { Write-Host "Couldn't find Hayabusa's Windows download in $($rel.tag_name)." -ForegroundColor Red; exit 1 }
Invoke-WebRequest $asset.browser_download_url -OutFile "$tmp\hayabusa.zip" -UseBasicParsing
if ($asset.digest -match '^sha256:(\w+)$') {
  if ((Get-FileHash "$tmp\hayabusa.zip" -Algorithm SHA256).Hash -ne $Matches[1].ToUpper()) { Write-Host "Hayabusa download is damaged; stopping." -ForegroundColor Red; exit 1 }
}
$hb = "$root\hayabusa"
if (Test-Path $hb) { Remove-Item $hb -Recurse -Force }
Expand-Archive "$tmp\hayabusa.zip" $hb -Force
$hexe = Get-ChildItem $hb -Filter 'hayabusa*.exe' -Recurse | Where-Object { $_.Name -notmatch 'live-response' } | Select-Object -First 1
if ($hexe.DirectoryName -ne $hb) { Get-ChildItem $hexe.DirectoryName | Move-Item -Destination $hb -Force; $hexe = Get-Item (Join-Path $hb $hexe.Name) }
Push-Location $hb; Invoke-Native $hexe.FullName @("update-rules") | Out-Null; Pop-Location
icacls $hb /grant "${User}:(OI)(CI)RX" | Out-Null
Write-Host "Hayabusa $($rel.tag_name): installed with fresh Sigma rules" -ForegroundColor Green

# ---- 3. PowerShell script logging (4104) and process command lines (4688) -----------------------
$k = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\PowerShell\ScriptBlockLogging'
New-Item $k -Force | Out-Null; Set-ItemProperty $k EnableScriptBlockLogging 1 -Type DWord
$k = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System\Audit'
New-Item $k -Force | Out-Null; Set-ItemProperty $k ProcessCreationIncludeCmdLine_Enabled 1 -Type DWord
auditpol /set /subcategory:"{0CCE922B-69AE-11D9-BED3-505054503030}" /success:enable | Out-Null  # Process Creation
Write-Host "PowerShell script logging and process command lines: on" -ForegroundColor Green

# ---- 4. Bait files with read auditing -----------------------------------------------------------
if (-not $NoBait) {
  $home2 = (Get-CimInstance Win32_UserProfile | Where-Object { $_.LocalPath -match "\\$([regex]::Escape($User))$" } | Select-Object -First 1).LocalPath
  if (-not $home2) { $home2 = $env:USERPROFILE }
  $docs = [Environment]::GetFolderPath('MyDocuments'); $desk = [Environment]::GetFolderPath('Desktop')
  if ($env:USERNAME -ne $User) { $docs = Join-Path $home2 'Documents'; $desk = Join-Path $home2 'Desktop' }
  $bait = @{
    (Join-Path $docs 'Passwords.kdbx') = $null
    (Join-Path $desk 'bank-logins.txt') = "Online banking`r`nuser: 41870233`r`npass: Lindenblatt!2019`r`n`r`nCard PIN reminder: see phone notes`r`n"
    (Join-Path $docs 'crypto-wallet-backup.txt') = "wallet backup - keep offline`r`nseed: orbit canvas maple ruin lucky cotton harvest oyster famous glide anchor stereo`r`n"
  }
  auditpol /set /subcategory:"{0CCE921D-69AE-11D9-BED3-505054503030}" /success:enable | Out-Null  # File System
  foreach ($f in $bait.Keys) {
    if (-not (Test-Path $f)) {
      if ($null -eq $bait[$f]) { $b = New-Object byte[] 4096; (New-Object Random).NextBytes($b); [IO.File]::WriteAllBytes($f, [byte[]](0x03,0xD9,0xA2,0x9A,0x67,0xFB,0x4B,0xB5) + $b) }
      else { Set-Content -Path $f -Value $bait[$f] -NoNewline -Encoding ASCII }
    }
    $acl = Get-Acl $f -Audit
    $acl.AddAuditRule((New-Object Security.AccessControl.FileSystemAuditRule('Everyone', 'ReadData', 'Success')))
    Set-Acl $f $acl
    Write-Host "Bait file (reads are recorded): $f" -ForegroundColor Green
  }
  # JARVIS reads the list from here, so redirected folders (OneDrive) are found too.
  ($bait.Keys -join "`r`n") | Set-Content "$root\bait.txt" -Encoding UTF8
}
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
& (Join-Path $PSScriptRoot 'setup_guard_mode.ps1') -User $User -Inner
Write-Host "Done. Restart JARVIS; the Defense screen shows Sysmon, Sigma rules and the bait files as on." -ForegroundColor Cyan
Write-Host "Don't open the bait files yourself: every read raises an alarm." -ForegroundColor Yellow
