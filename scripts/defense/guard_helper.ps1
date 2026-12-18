# JARVIS Guard helper. setup_guard_mode.ps1 copies this to C:\ProgramData\JarvisDefense\guard\guard.ps1, where only
# SYSTEM and administrators may change it, and Windows runs it as SYSTEM whenever JARVIS writes its wake-up event
# (Application log, source JarvisGuard, event 7700), and every 2 minutes in case an event is missed.
#
# JARVIS runs as your normal account, so it can't change the firewall or freeze other programs itself. It drops a
# small request file in guard\requests and this helper does the work. It knows two fixed actions and checks every
# value it is given:
#   guard     block internet addresses (rules "JARVIS block <ip> in/out", the same as the Block button) and cut
#             their open connections; freeze (suspend) programs by process id, never Windows' own.
#   lockdown  block every internet address in and out except Telegram's and your DNS servers (the home network is
#             never blocked), cut the open internet connections, and make sure the firewall is on.
# It never undoes anything. Anything running as you, an intruder too, can drop a request file, so lifting a lockdown
# and resuming a program go through Windows' admin prompt on the PC instead (All clear / Resume on the Defense screen).
param([switch]$Test)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Numerics  # Windows PowerShell 5.1 doesn't load it by itself
$Root = if ($PSScriptRoot) { $PSScriptRoot } else { 'C:\ProgramData\JarvisDefense\guard' }
$Req = Join-Path $Root 'requests'
$Log = Join-Path $Root 'log.txt'
$LockRule = 'JARVIS lockdown'
$MaxIps, $MaxPids = 64, 16

function Say([string]$m) {
    try {
        if ((Test-Path $Log) -and (Get-Item $Log).Length -gt 1MB) { Move-Item $Log "$Log.old" -Force }
        Add-Content -Path $Log -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $m" -Encoding UTF8
    } catch {}
}

# Never blocked: this PC, the home network, link-local, multicast, and Telegram (so the phone still reaches JARVIS).
$Home4 = '0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16', '172.16.0.0/12', '192.168.0.0/16', '224.0.0.0/3'
$Home6 = '::/126', 'fc00::/7', 'fe80::/10', 'ff00::/8'
$Telegram = '91.105.192.0/23', '91.108.0.0/16', '95.161.64.0/20', '149.154.160.0/20', '185.76.151.0/24',
            '2001:67c:4e8::/48', '2001:b28:f23c::/46', '2a0a:f280::/32'
# Never frozen: Windows' own processes and the security tools.
$Protected = 'system', 'idle', 'registry', 'smss', 'csrss', 'wininit', 'winlogon', 'services', 'lsass', 'lsaiso', 'svchost',
             'msmpeng', 'nissrv', 'securityhealthservice', 'mpdefendercoreservice', 'dwm', 'fontdrvhost', 'sysmon64', 'sysmon',
             'explorer', 'memcompression', 'memory compression', 'taskhostw', 'conhost', 'spoolsv', 'audiodg'

function Parse-Ip([string]$s) {
    $ip = $null
    if (-not $s -or $s.Length -gt 45 -or -not [System.Net.IPAddress]::TryParse($s.Trim(), [ref]$ip)) { return $null }
    if ($ip.IsIPv4MappedToIPv6) { $ip = $ip.MapToIPv4() }
    if ($ip.AddressFamily -eq 'InterNetworkV6') { $ip.ScopeId = 0 }
    return $ip
}

function Big([System.Net.IPAddress]$ip) {
    $b = $ip.GetAddressBytes(); [array]::Reverse($b)
    return [System.Numerics.BigInteger]::new([byte[]]($b + [byte]0))  # little-endian, unsigned
}

function From-Big([System.Numerics.BigInteger]$n, [int]$len) {
    $raw = $n.ToByteArray(); $b = New-Object byte[] $len
    for ($i = 0; $i -lt [Math]::Min($len, $raw.Length); $i++) { $b[$len - 1 - $i] = $raw[$i] }
    return ([System.Net.IPAddress]::new($b)).ToString()
}

function Range([string]$cidr) {
    # [first, last, family] of a CIDR block or a single address
    $parts = $cidr.Trim().Split('/'); $ip = Parse-Ip $parts[0]
    if (-not $ip) { return $null }
    $bits = if ($ip.AddressFamily -eq 'InterNetwork') { 32 } else { 128 }
    $prefix = if ($parts.Count -gt 1) { [int]$parts[1] } else { $bits }
    if ($prefix -lt 0 -or $prefix -gt $bits) { return $null }
    $size = [System.Numerics.BigInteger]::Pow(2, $bits - $prefix)
    $first = (Big $ip) / $size * $size
    return , @($first, ($first + $size - 1), $bits)
}

function In-List([System.Net.IPAddress]$ip, [string[]]$list) {
    $n = Big $ip
    foreach ($c in $list) {
        $r = Range $c
        if ($r -and $r[2] -eq $(if ($ip.AddressFamily -eq 'InterNetwork') { 32 } else { 128 }) -and $n -ge $r[0] -and $n -le $r[1]) { return $true }
    }
    return $false
}

function Outside([string[]]$keep, [int]$bits) {
    # Every address of one family that is NOT in $keep, as "first-last" ranges the firewall understands.
    $len = $bits / 8
    $rs = @($keep | ForEach-Object { Range $_ } | Where-Object { $_ -and $_[2] -eq $bits } | Sort-Object { $_[0] })
    $out = New-Object System.Collections.Generic.List[string]
    $next = [System.Numerics.BigInteger]::Zero
    $max = [System.Numerics.BigInteger]::Pow(2, $bits) - 1
    foreach ($r in $rs) {
        if ($r[0] -gt $next) { $out.Add("$(From-Big $next $len)-$(From-Big ($r[0] - 1) $len)") }
        if ($r[1] + 1 -gt $next) { $next = $r[1] + 1 }
    }
    if ($next -le $max) { $out.Add("$(From-Big $next $len)-$(From-Big $max $len)") }
    return , $out.ToArray()
}

function Keep-List {
    $k = New-Object System.Collections.Generic.List[string]
    $Home4 + $Home6 + $Telegram | ForEach-Object { $k.Add($_) }
    $extra = Join-Path $Root 'telegram.txt'  # Telegram's own list, downloaded by the setup script
    if (Test-Path $extra) { Get-Content $extra | Where-Object { $_ -match '^[0-9a-fA-F:.]+/\d+$' } | ForEach-Object { $k.Add($_) } }
    if (-not $Test) {
        try { Resolve-DnsName api.telegram.org -ErrorAction Stop | Where-Object { $_.IPAddress } | ForEach-Object { $k.Add($_.IPAddress) } } catch {}
        try { Get-DnsClientServerAddress | ForEach-Object { $_.ServerAddresses } | ForEach-Object { $k.Add($_) } } catch {}
    }
    return , $k.ToArray()
}

$script:Native = $false
function Load-Native {
    if ($script:Native) { return }
    Add-Type -Namespace JarvisGuard -Name Native -MemberDefinition @'
[DllImport("ntdll.dll")] public static extern int NtSuspendProcess(IntPtr h);
[StructLayout(LayoutKind.Sequential)] public struct Row { public uint State, LocalAddr, LocalPort, RemoteAddr, RemotePort; }
[DllImport("iphlpapi.dll")] public static extern int SetTcpEntry(ref Row r);
public static int Cut(string la, int lp, string ra, int rp) {
    Row r = new Row(); r.State = 12;  // MIB_TCP_STATE_DELETE_TCB: reset this connection
    r.LocalAddr = System.BitConverter.ToUInt32(System.Net.IPAddress.Parse(la).GetAddressBytes(), 0);
    r.RemoteAddr = System.BitConverter.ToUInt32(System.Net.IPAddress.Parse(ra).GetAddressBytes(), 0);
    r.LocalPort = (uint)(((lp >> 8) & 0xFF) | ((lp & 0xFF) << 8));
    r.RemotePort = (uint)(((rp >> 8) & 0xFF) | ((rp & 0xFF) << 8));
    return SetTcpEntry(ref r);
}
'@
    $script:Native = $true
}

function Cut-Connections([scriptblock]$which) {
    # Reset open IPv4 TCP connections the block rules would not stop (rules only stop new ones). IPv6 can't be reset
    # this way; the frozen program or the rules handle those.
    $n = 0
    try {
        Load-Native
        Get-NetTCPConnection -State Established -ErrorAction Stop | Where-Object { $_.RemoteAddress -match '^\d+\.\d+\.\d+\.\d+$' } |
            Where-Object $which | ForEach-Object {
                if ([JarvisGuard.Native]::Cut($_.LocalAddress, $_.LocalPort, $_.RemoteAddress, $_.RemotePort) -eq 0) { $n++ }
            }
    } catch { Say "  cutting connections failed: $($_.Exception.Message)" }
    return $n
}

function Do-Guard($r) {
    $ips = @($r.ips | Select-Object -First $MaxIps | ForEach-Object { Parse-Ip ([string]$_) } | Where-Object { $_ })
    $keep = Keep-List
    $done = @()
    foreach ($ip in $ips) {
        $a = $ip.ToString()
        if (In-List $ip $keep) { Say "  refused to block $a (home network, this PC or Telegram)"; continue }
        $name = "JARVIS block $a"
        if (-not (Get-NetFirewallRule -DisplayName "$name in" -ErrorAction SilentlyContinue)) {
            New-NetFirewallRule -DisplayName "$name in" -Direction Inbound -Action Block -RemoteAddress $a | Out-Null
            New-NetFirewallRule -DisplayName "$name out" -Direction Outbound -Action Block -RemoteAddress $a | Out-Null
        }
        $done += $a
        Say "  blocked $a"
    }
    if ($done) { Say "  cut $(Cut-Connections { $done -contains $_.RemoteAddress }) open connection(s)" }
    foreach ($item in @($r.pids | Select-Object -First $MaxPids)) {
        # Each entry names the program it should be: Windows reuses process ids, so an id alone could
        # by now belong to something else. Without a name, nothing is frozen.
        $id = $item.pid; $want = [string]$item.name
        $procId = 0
        if (-not [int]::TryParse([string]$id, [ref]$procId) -or $procId -le 4 -or $procId -eq $PID -or -not $want) { Say "  refused pid '$id' (no program name)"; continue }
        $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if (-not $p) { Say "  pid $procId is already gone"; continue }
        $have = "$($p.ProcessName).exe".ToLower()
        if ($have -ne $want.ToLower() -and $p.ProcessName.ToLower() -ne $want.ToLower()) { Say "  pid $procId is now $have, not ${want}: left alone"; continue }
        if ($Protected -contains $p.ProcessName.ToLower()) { Say "  refused to freeze $($p.ProcessName) (pid $procId): part of Windows"; continue }
        try {
            Load-Native
            $rc = [JarvisGuard.Native]::NtSuspendProcess($p.Handle)
            Say "  froze $($p.ProcessName) (pid $procId)$(if ($rc) { " - status $rc" })"
        } catch { Say "  couldn't freeze pid ${procId}: $($_.Exception.Message)" }
    }
}

function Do-Lockdown {
    $keep = Keep-List
    $v4 = Outside $keep 32
    $v6 = Outside $keep 128
    $all = @($v4) + @($v6)
    Get-NetFirewallRule -DisplayName "$LockRule*" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Set-NetFirewallProfile -All -Enabled True
    New-NetFirewallRule -DisplayName "$LockRule in" -Direction Inbound -Action Block -RemoteAddress $all | Out-Null
    New-NetFirewallRule -DisplayName "$LockRule out" -Direction Outbound -Action Block -RemoteAddress $all | Out-Null
    $cut = Cut-Connections { $ip = Parse-Ip $_.RemoteAddress; $ip -and -not (In-List $ip $keep) }
    Say "  lockdown on: $($all.Count) blocked ranges, $($keep.Count) kept, cut $cut open connection(s)"
}

if ($Test) { return }  # the tests load the functions only

$deadline = (Get-Date).AddSeconds(20)
do {
    foreach ($f in @(Get-ChildItem -Path $Req -Filter '*.json' -File -ErrorAction SilentlyContinue |
            Where-Object { -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } | Sort-Object Name)) {
        $text = $null
        try {
            if ($f.Length -le 65536) { $text = [IO.File]::ReadAllText($f.FullName) }
            Remove-Item $f.FullName -Force
            $r = $text | ConvertFrom-Json
        } catch { Say "unreadable request $($f.Name)"; continue }
        Say "request $($f.Name): $($r.action)"
        switch ([string]$r.action) {
            'guard' { Do-Guard $r }
            'lockdown' { Do-Lockdown }
            default { Say "  unknown action, ignored" }
        }
    }
    Get-ChildItem -Path $Req -Filter '*.tmp' -File -ErrorAction SilentlyContinue | Where-Object { $_.LastWriteTime -lt (Get-Date).AddMinutes(-10) } | Remove-Item -Force
    Start-Sleep -Seconds 2
} while ((Get-Date) -lt $deadline -and (Get-ChildItem -Path $Req -Filter '*.json' -File -ErrorAction SilentlyContinue))
