#!/usr/bin/env bash
# install_wifi_helper.sh - add the root-owned WiFi helper to a Kali lab VM that was set up before it
# existed, and narrow the sudo rule to just that helper. Run it once INSIDE the VM:
#     sudo bash install_wifi_helper.sh
# Safe to re-run. It changes nothing about which networks may be tested (that gate is host-side).
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run with sudo."; exit 1; }

echo "==> WiFi helper: a single root-owned command, allowed in sudo (replaces the old per-binary rule)"
install -d -m 755 /usr/local/sbin
cat > /usr/local/sbin/jarvis-wifi <<'JARVIS_WIFI'
#!/usr/bin/env bash
# jarvis-wifi - the ONLY WiFi command JARVIS may run as root in the Kali lab VM.
#
# It is installed at /usr/local/sbin/jarvis-wifi (root-owned, 0755) and allowed in
# /etc/sudoers.d/jarvis-wifi as a single NOPASSWD command. JARVIS calls it as:
#     sudo /usr/local/sbin/jarvis-wifi scan    <iface> <ssid> <seconds>
#     sudo /usr/local/sbin/jarvis-wifi capture <iface> <ssid> <seconds> <outbase>
#
# Why a wrapper instead of letting JARVIS run airodump-ng directly:
#   - The old rule allowed `airodump-ng`, but JARVIS ran `sudo timeout N airodump-ng`.
#     `timeout` is not airodump-ng, so sudo demanded a password and (over key-only SSH,
#     no TTY) every WiFi run failed with "a terminal is required to read the password".
#   - Adding `timeout` to the sudo rule would let the VM user run ANY command as root
#     (`sudo timeout 1 sh -c ...`). A wrapper keeps the rule to this one vetted script.
#   - The whole script runs as root, so its own `timeout` can stop the root airodump-ng;
#     an unprivileged `timeout` cannot signal a root child, so the capture would overrun.
#   - It also does the monitor-mode dance (airmon-ng) the old code skipped, and always
#     puts the adapter back to managed mode and restarts NetworkManager when it is done.
#
# Targets are authorized host-side by JARVIS's gate before this ever runs; this script
# decides nothing about which network is tested, only that the mechanics are safe.

set -euo pipefail
export PATH=/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin

die() { echo "jarvis-wifi: $*" >&2; exit 2; }
[[ $EUID -eq 0 ]] || die "must run as root (via sudo)"

mode="${1:-}"; iface="${2:-}"; ssid="${3:-}"; seconds="${4:-}"; outbase="${5:-}"
case "$mode" in scan|capture) ;; *) die "mode must be 'scan' or 'capture'";; esac
[[ "$iface" =~ ^[A-Za-z0-9]+$ ]]        || die "bad interface name"
[[ -n "$ssid" && ${#ssid} -le 64 ]]     || die "bad ssid"
[[ "$seconds" =~ ^[0-9]+$ ]] && (( seconds >= 1 && seconds <= 600 )) || die "seconds must be 1..600"
iw dev 2>/dev/null | awk '{print $2}' | grep -qx "$iface" || die "no such wireless interface: $iface"

mon=""
cleanup() {
  set +e
  [[ -n "$mon" ]] && airmon-ng stop "$mon" >/dev/null 2>&1
  systemctl restart NetworkManager >/dev/null 2>&1 || service NetworkManager restart >/dev/null 2>&1
}
trap cleanup EXIT

# Free the adapter and enter monitor mode; airmon-ng names the monitor interface (often <iface>mon).
airmon-ng check kill >/dev/null 2>&1 || true
airmon-ng start "$iface" >/dev/null 2>&1 || die "could not enable monitor mode on $iface"
mon="$(iw dev 2>/dev/null | awk '/Interface/{print $2}' | grep -E 'mon|^mon' | head -n1)"
[[ -z "$mon" ]] && mon="$(iw dev 2>/dev/null | awk '/type monitor/{print prev} {prev=$2}' | head -n1)"
[[ -n "$mon" ]] || die "monitor interface did not come up"

if [[ "$mode" == "scan" ]]; then
  work="$(mktemp -d)"; trap 'rm -rf "$work"; cleanup' EXIT
  timeout "$seconds" airodump-ng --essid "$ssid" -w "$work/scan" --output-format csv "$mon" >/dev/null 2>&1 || true
  echo "=== access points and clients for $ssid (${seconds}s) ==="
  cat "$work"/scan-*.csv 2>/dev/null || echo "(no data captured - the network may be out of range)"
else
  # Confine the output to JARVIS's workspace; take only the file name the caller asked for.
  base="/home/jarvis/work/$(basename -- "$outbase")"
  install -d -o jarvis -g jarvis /home/jarvis/work
  rm -f "${base}"-*.cap "${base}"-*.csv 2>/dev/null || true
  timeout "$seconds" airodump-ng --essid "$ssid" -w "$base" "$mon" >/dev/null 2>&1 || true
  cap="$(ls -1t "${base}"-*.cap 2>/dev/null | head -n1 || true)"
  chown -R jarvis:jarvis /home/jarvis/work 2>/dev/null || true
  if [[ -n "$cap" ]]; then
    echo "=== handshake check on $cap ==="
    aircrack-ng "$cap" 2>/dev/null | grep -Ei 'handshake|WPA|[0-9]+ handshake' || true
    echo "Saved capture: $cap  (test your own password with: aircrack-ng -w <wordlist> '$cap')"
  else
    echo "No capture file was written (no adapter data; the network may be out of range)."
  fi
fi
JARVIS_WIFI
chown root:root /usr/local/sbin/jarvis-wifi
chmod 0755 /usr/local/sbin/jarvis-wifi
rm -f /etc/sudoers.d/jarvis-wifi
cat > /etc/sudoers.d/jarvis-wifi <<'SUDO'
# JARVIS may run only this one vetted helper as root (WiFi testing of your OWN network; the
# authorization gate is enforced host-side). The helper runs timeout + airmon-ng + airodump-ng
# itself, so no other command is needed. Do not add bare `timeout`/`airodump-ng` here: `sudo
# timeout 1 sh -c ...` would be a root shell.
jarvis ALL=(root) NOPASSWD: /usr/local/sbin/jarvis-wifi
SUDO
chmod 440 /etc/sudoers.d/jarvis-wifi
visudo -cf /etc/sudoers.d/jarvis-wifi >/dev/null && echo "   sudo rule OK" || { echo "   sudo rule INVALID - removing it"; rm -f /etc/sudoers.d/jarvis-wifi; exit 1; }

echo ""
echo "Done. The old per-binary rule (airmon-ng/airodump-ng/aircrack-ng) is gone; JARVIS now runs"
echo "only /usr/local/sbin/jarvis-wifi as root. Try WiFi scan/capture from JARVIS again."
