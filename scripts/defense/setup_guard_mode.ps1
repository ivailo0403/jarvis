# One-time setup for JARVIS's Guard mode. Run in PowerShell as administrator, from the jarvis folder:
#   powershell -ExecutionPolicy Bypass -File scripts\defense\setup_guard_mode.ps1
# (setup_deep_defense.ps1 runs it too.) Running it again is harmless and updates the helper.
#
# What it sets up:
#   1. C:\ProgramData\JarvisDefense\guard\guard.ps1: the helper (from guard_helper.ps1). Only SYSTEM and
#      administrators may change it; your account may only read it.
#   2. guard\requests: the one folder your account may write, where JARVIS drops its requests.
#   3. The event source "JarvisGuard" in the Application log, so JARVIS can wake the helper.
#   4. The task "JARVIS Guard", run by Windows as SYSTEM when that event appears and every 2 minutes.
#   5. guard\telegram.txt: Telegram's published address list, so a lockdown keeps your phone connected.
# Nothing here blocks or freezes anything by itself; see docs\DEFENSE.md, "Guard mode".
param([string]$User = $env:USERNAME, [switch]$Inner)
$ErrorActionPreference = 'Stop'
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Host "Run this in PowerShell opened with 'Run as administrator'." -ForegroundColor Red; exit 1 }

$src = Join-Path $PSScriptRoot 'guard_helper.ps1'
if (-not (Test-Path $src)) { Write-Host "guard_helper.ps1 is missing next to this script." -ForegroundColor Red; exit 1 }
$dir = 'C:\ProgramData\JarvisDefense\guard'
$sid = (New-Object Security.Principal.NTAccount($User)).Translate([Security.Principal.SecurityIdentifier]).Value

# The folder: SYSTEM and administrators full, you read. requests\: you may add and remove files, nothing more.
New-Item -ItemType Directory -Force $dir, "$dir\requests" | Out-Null
icacls $dir /inheritance:r /grant '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' "*${sid}:(OI)(CI)RX" | Out-Null
icacls "$dir\requests" /grant "*${sid}:(OI)(CI)M" | Out-Null
Copy-Item $src "$dir\guard.ps1" -Force
Write-Host "Guard helper: $dir\guard.ps1 (only administrators may change it)" -ForegroundColor Green

# Telegram's own list of its addresses; the helper also has a built-in copy and asks DNS at lockdown time.
try {
    $list = (Invoke-WebRequest -UseBasicParsing -TimeoutSec 20 'https://core.telegram.org/resources/cidr.txt').Content
    $good = @($list -split "`r?`n" | Where-Object { $_ -match '^[0-9a-fA-F:.]+/\d+$' })
    if ($good.Count -ge 3) { Set-Content -Path "$dir\telegram.txt" -Value $good -Encoding ASCII; Write-Host "Telegram addresses: $($good.Count) ranges saved" -ForegroundColor Green }
} catch { Write-Host "Couldn't download Telegram's address list; the built-in one is used." -ForegroundColor Yellow }

# The event source JARVIS writes to (needs admin once; writing to it afterwards doesn't).
if (-not [System.Diagnostics.EventLog]::SourceExists('JarvisGuard')) { New-EventLog -LogName Application -Source 'JarvisGuard' }
Write-Host "Event source JarvisGuard: ready" -ForegroundColor Green

# The task: on JARVIS's event (Application log, JarvisGuard, 7700) and every 2 minutes, as SYSTEM.
$class = Get-CimClass -ClassName MSFT_TaskEventTrigger -Namespace Root/Microsoft/Windows/TaskScheduler
$onEvent = $class | New-CimInstance -ClientOnly
$onEvent.Enabled = $true
$onEvent.Subscription = '<QueryList><Query Id="0" Path="Application"><Select Path="Application">' +
    "*[System[Provider[@Name='JarvisGuard'] and EventID=7700]]</Select></Query></QueryList>"
$every = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 2)
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$dir\guard.ps1`""
$principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 3) -MultipleInstances Queue
Register-ScheduledTask -TaskName 'JARVIS Guard' -Action $action -Trigger @($onEvent, $every) -Principal $principal -Settings $settings -Force | Out-Null
Write-Host "Task 'JARVIS Guard': runs as SYSTEM when JARVIS asks, and every 2 minutes" -ForegroundColor Green

if (-not $Inner) { Write-Host "Done. Restart JARVIS; Apps > Defense shows Guard mode as ready." -ForegroundColor Cyan }
