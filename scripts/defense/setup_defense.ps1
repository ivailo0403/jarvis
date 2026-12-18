# One-time setup for JARVIS's Defense screen (Apps > Defense). Run in PowerShell as administrator:
#   powershell -ExecutionPolicy Bypass -File scripts\defense\setup_defense.ps1
# It only turns logging on and lets your own account read those logs. Running it again is harmless.
#   1. The Windows firewall logs the connections it blocks, into C:\ProgramData\JarvisDefense\pfirewall.log,
#      a folder your account may read (the default log folder is for administrators only), and a small
#      task (run by Windows as SYSTEM every 5 minutes) keeps the log file itself readable for you.
#   2. Your account joins "Event Log Readers", so JARVIS can read failed sign-ins from the Security log.
#   3. Windows records failed sign-ins (usually on already).
# Sign out of Windows and back in afterwards, so the new group membership applies.
param([string]$User = $env:USERNAME, [switch]$Inner)
$ErrorActionPreference = 'Stop'
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Host "Run this in PowerShell opened with 'Run as administrator'." -ForegroundColor Red; exit 1 }

$dir = 'C:\ProgramData\JarvisDefense'
New-Item -ItemType Directory -Force $dir | Out-Null
icacls $dir /grant "NT SERVICE\MpsSvc:(OI)(CI)M" /grant "${User}:(OI)(CI)R" | Out-Null
Set-NetFirewallProfile -All -LogBlocked True -LogMaxSizeKilobytes 16384 -LogFileName "$dir\pfirewall.log"
Write-Host "Firewall: logging blocked connections to $dir\pfirewall.log" -ForegroundColor Green

# The firewall gives its log file its own permissions (administrators only), whatever the folder allows,
# and again whenever it starts a new file. A small task, run by Windows itself (SYSTEM) at start-up and every
# 5 minutes, gives your account read access to it. If that is ever refused, it copies the log (read-only)
# into $dir\readable instead. The command lives inside the task, so there is no script file to tamper with.
$sid = (New-Object Security.Principal.NTAccount($User)).Translate([Security.Principal.SecurityIdentifier]).Value
New-Item -ItemType Directory -Force "$dir\readable" | Out-Null
# Only SYSTEM and administrators may write there, so nobody can plant a file for the task to write over.
icacls "$dir\readable" /inheritance:r /grant '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' "*${sid}:(OI)(CI)R" | Out-Null
$cmd = "`$f='$dir\pfirewall.log'; `$bad=0; foreach(`$p in `$f,(`$f+'.old')){ if(Test-Path `$p){ icacls `$p /grant '*${sid}:R' /q | Out-Null; if(`$LASTEXITCODE){ `$bad=1 } } }; " +
       "if(`$bad){ robocopy '$dir' '$dir\readable' pfirewall.log /B /R:0 /W:0 /NP /NJH /NJS | Out-Null }"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -Command `"$cmd`""
$triggers = @((New-ScheduledTaskTrigger -AtStartup), (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)))
$principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 2)
Register-ScheduledTask -TaskName 'JARVIS firewall log access' -Action $action -Trigger $triggers -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName 'JARVIS firewall log access'
Write-Host "Firewall log: $User may read it (task 'JARVIS firewall log access' keeps it that way)" -ForegroundColor Green

# By its SID (S-1-5-32-573), so it works whatever language Windows is in.
$members = @(Get-LocalGroupMember -SID 'S-1-5-32-573' -ErrorAction SilentlyContinue | ForEach-Object { $_.Name.Split('\')[-1] })
if ($members -notcontains $User) { Add-LocalGroupMember -SID 'S-1-5-32-573' -Member $User }
Write-Host "$User can read the Security log (Event Log Readers)" -ForegroundColor Green

auditpol /set /subcategory:"{0CCE9215-69AE-11D9-BED3-505054503030}" /failure:enable | Out-Null  # the "Logon" subcategory, by GUID
Write-Host "Failed sign-ins are recorded" -ForegroundColor Green
if ($Inner) { Write-Host "Basic setup done. Next: Sysmon, Hayabusa and the bait files (a few minutes of downloads)..." -ForegroundColor Cyan }
else { Write-Host "Done. Sign out of Windows and back in once, then open Apps > Defense." -ForegroundColor Cyan }
