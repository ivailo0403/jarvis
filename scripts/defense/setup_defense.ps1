# One-time setup for JARVIS's Defense screen (Apps > Defense). Run in PowerShell as administrator:
#   powershell -ExecutionPolicy Bypass -File scripts\defense\setup_defense.ps1
# It only turns logging on and lets your own account read those logs. Running it again is harmless.
#   1. The Windows firewall logs the connections it blocks, into C:\ProgramData\JarvisDefense\pfirewall.log,
#      a folder your account may read (the default log folder is for administrators only).
#   2. Your account joins "Event Log Readers", so JARVIS can read failed sign-ins from the Security log.
#   3. Windows records failed sign-ins (usually on already).
# Sign out of Windows and back in afterwards, so the new group membership applies.
param([string]$User = $env:USERNAME)
$ErrorActionPreference = 'Stop'
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Host "Run this in PowerShell opened with 'Run as administrator'." -ForegroundColor Red; exit 1 }

$dir = 'C:\ProgramData\JarvisDefense'
New-Item -ItemType Directory -Force $dir | Out-Null
icacls $dir /grant "NT SERVICE\MpsSvc:(OI)(CI)M" /grant "${User}:(OI)(CI)R" | Out-Null
Set-NetFirewallProfile -All -LogBlocked True -LogMaxSizeKilobytes 16384 -LogFileName "$dir\pfirewall.log"
Write-Host "Firewall: logging blocked connections to $dir\pfirewall.log" -ForegroundColor Green

# By its SID (S-1-5-32-573), so it works whatever language Windows is in.
$members = @(Get-LocalGroupMember -SID 'S-1-5-32-573' -ErrorAction SilentlyContinue | ForEach-Object { $_.Name.Split('\')[-1] })
if ($members -notcontains $User) { Add-LocalGroupMember -SID 'S-1-5-32-573' -Member $User }
Write-Host "$User can read the Security log (Event Log Readers)" -ForegroundColor Green

auditpol /set /subcategory:"{0CCE9215-69AE-11D9-BED3-505054503030}" /failure:enable | Out-Null  # the "Logon" subcategory, by GUID
Write-Host "Failed sign-ins are recorded" -ForegroundColor Green
Write-Host "Done. Sign out of Windows and back in once, then open Apps > Defense." -ForegroundColor Cyan
