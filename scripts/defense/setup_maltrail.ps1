# One-time setup for Maltrail on this PC, so the Defense screen also shows traffic to known-bad addresses and
# domains (malware command servers, phishing, crypto-miners, known attackers). Run in PowerShell as administrator,
# from the jarvis folder:
#   powershell -ExecutionPolicy Bypass -File scripts\defense\setup_maltrail.ps1
# Running it again is harmless (it updates Maltrail and keeps its settings).
#
# Maltrail (https://github.com/stamparm/maltrail, MIT; its trail lists are free for defending your own network)
# watches this PC's network traffic and writes one line per hit to C:\ProgramData\Maltrail\logs, which JARVIS
# reads. It needs Npcap, the packet-capture driver Wireshark also uses. This script:
#   1. checks Npcap (if it's missing, it opens the download page: install it with "WinPcap API-compatible mode"
#      ticked, then run this script again);
#   2. downloads Maltrail (version 3.6 unless you pass -Version) and runs Maltrail's own Windows installer, which
#      verifies the sensor's checksum and starts it at boot as SYSTEM (task "Maltrail sensor"). Not 3.7: its Windows
#      sensor crashes (access violation) while loading any trail list over 4 MB, i.e. always. -Version latest takes
#      the newest release once that is fixed;
#   3. keeps its memory small (64 MB capture buffer) for a PC that also runs a local AI model;
#   4. refreshes the list of bad addresses once a day itself (task "JARVIS Maltrail trails"), checked against its
#      published checksum, so no Python interpreter has to run as SYSTEM.
param([string]$Version = '3.6')
$ErrorActionPreference = 'Stop'
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Host "Run this in PowerShell opened with 'Run as administrator'." -ForegroundColor Red; exit 1 }
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Invoke-Native([scriptblock]$cmd) {
    # Windows PowerShell 5.1 + 'Stop' turns any stderr line of a program into a fatal error; programs print banners there.
    $ErrorActionPreference = 'Continue'
    & $cmd 2>&1 | ForEach-Object { "$_" }
}

# 1. Npcap
if (-not (Get-Service -Name npcap -ErrorAction SilentlyContinue)) {
    Write-Host "Npcap isn't installed. Maltrail needs it to see network traffic." -ForegroundColor Yellow
    Write-Host "Opening https://npcap.com/#download : run the installer, tick 'Install Npcap in WinPcap API-compatible Mode'," -ForegroundColor Yellow
    Write-Host "then run this script again." -ForegroundColor Yellow
    Start-Process 'https://npcap.com/#download'
    exit 2
}
Write-Host "Npcap: installed" -ForegroundColor Green

# 2. Maltrail's own installer, from its latest release
$tag = if ($Version -eq 'latest') {
    (Invoke-RestMethod -UseBasicParsing -Uri 'https://api.github.com/repos/stamparm/maltrail/releases/latest' -Headers @{ 'User-Agent' = 'jarvis-setup' }).tag_name
} else { $Version }
if ($tag -notmatch '^[\w.\-]+$') { Write-Host "Unexpected release name: '$tag'" -ForegroundColor Red; exit 1 }
$tmp = Join-Path $env:TEMP "jarvis-maltrail-$([guid]::NewGuid().ToString('N').Substring(0, 8))"
New-Item -ItemType Directory -Force $tmp | Out-Null
Write-Host "Downloading Maltrail $tag ..." -ForegroundColor Cyan
Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/stamparm/maltrail/archive/refs/tags/$tag.zip" -OutFile "$tmp\src.zip"
Expand-Archive -Path "$tmp\src.zip" -DestinationPath $tmp -Force
$src = Get-ChildItem $tmp -Directory | Where-Object { Test-Path (Join-Path $_.FullName 'install.ps1') } | Select-Object -First 1
if (-not $src) { Write-Host "The download has no install.ps1; Maltrail's layout changed. Nothing was installed." -ForegroundColor Red; exit 1 }
$prefix, $dataRoot = "$env:ProgramFiles\Maltrail", "$env:ProgramData\Maltrail"
Invoke-Native { powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $src.FullName 'install.ps1') -Version $tag -Prefix $prefix -DataRoot $dataRoot }
if (-not (Test-Path "$prefix\maltrail-sensor.exe")) { Write-Host "Maltrail's installer didn't finish (see above)." -ForegroundColor Red; exit 1 }

# 3. Small memory footprint, and trail updates owned by the task below
$conf = "$prefix\maltrail.conf"
$lines = [System.Collections.Generic.List[string]](Get-Content $conf)
function Set-Conf([string]$key, [string]$value) {
    $i = $lines.FindIndex([Predicate[string]] { param($l) $l -match "^#?\s*$key\s" })
    if ($i -ge 0) { $lines[$i] = "$key $value" } else { $lines.Add("$key $value") }
}
Set-Conf 'CAPTURE_BUFFER_SIZE' '64MB'
Set-Conf 'DISABLE_TRAIL_UPDATES' 'true'
[IO.File]::WriteAllLines($conf, $lines, (New-Object Text.UTF8Encoding($false)))
Write-Host "Maltrail settings: 64 MB capture buffer, trail lists refreshed daily by JARVIS's task" -ForegroundColor Green

# 4. Daily trail refresh as SYSTEM. The script lives under Program Files, where only administrators may write.
$trails = "$dataRoot\state\trails.csv"
$refresh = @"
`$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
`$base = 'https://github.com/stamparm/trails/releases/latest/download/trails.csv'
`$dst = '$trails'
`$gz = "`$dst.jarvis.gz"; `$new = "`$dst.jarvis.new"
try {
    `$want = ((Invoke-WebRequest -UseBasicParsing "`$base.sha256").Content.Trim() -split '\s+')[0].ToLower()
    if (`$want -notmatch '^[0-9a-f]{64}$') { throw "no checksum" }
    if ((Test-Path `$dst) -and (Get-FileHash -Algorithm SHA256 `$dst).Hash.ToLower() -eq `$want) { exit 0 }
    Invoke-WebRequest -UseBasicParsing "`$base.gz" -OutFile `$gz
    `$in = [IO.File]::OpenRead(`$gz); `$out = [IO.File]::Create(`$new)
    try { `$z = New-Object IO.Compression.GZipStream(`$in, [IO.Compression.CompressionMode]::Decompress); `$z.CopyTo(`$out); `$z.Dispose() } finally { `$out.Dispose(); `$in.Dispose() }
    if ((Get-FileHash -Algorithm SHA256 `$new).Hash.ToLower() -ne `$want) { throw "checksum mismatch" }
    Move-Item -Force `$new `$dst
} finally { Remove-Item -Force `$gz, `$new -ErrorAction SilentlyContinue }
"@
Set-Content -Path "$prefix\jarvis_trails.ps1" -Value $refresh -Encoding UTF8
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$prefix\jarvis_trails.ps1`""
$trigger = New-ScheduledTaskTrigger -Daily -At '04:30'
$principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
Register-ScheduledTask -TaskName 'JARVIS Maltrail trails' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName 'JARVIS Maltrail trails'
Write-Host "Task 'JARVIS Maltrail trails': refreshes the bad-address lists daily (first run now)" -ForegroundColor Green

# Restart the sensor so it picks up the settings.
Stop-ScheduledTask -TaskName 'Maltrail sensor' -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
Start-ScheduledTask -TaskName 'Maltrail sensor'
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 20  # it loads ~2 million trails first
$running = Get-Process -Name maltrail-sensor -ErrorAction SilentlyContinue
if ($running) {
    Write-Host "Maltrail sensor: running (pid $($running.Id -join ', '), $([int](($running | Measure-Object WorkingSet64 -Sum).Sum / 1MB)) MB)" -ForegroundColor Green
} else {
    Write-Host "Maltrail sensor: NOT running. Check: & '$prefix\maltrail-sensor.exe' -c '$conf' -T" -ForegroundColor Red
    exit 1
}
Write-Host "Done. Restart JARVIS; Apps > Defense shows Maltrail as on. Its hits appear as 'Known-bad address'." -ForegroundColor Cyan
