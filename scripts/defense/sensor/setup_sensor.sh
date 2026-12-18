#!/bin/sh
# Suricata on an always-on sensor box, feeding JARVIS's Defense screen. Debian, Ubuntu or Kali; run as root:
#   sudo sh setup_sensor.sh --iface eth1 --pc-key "ssh-ed25519 AAAA... jarvis-sensor"
#
# The box has to SEE the home network's traffic, or Suricata only watches itself. Usually that means a managed
# switch with port mirroring between the router and everything else, with the mirror port wired to the box's
# --iface (a second network port, so the box keeps its own connection on the first). See docs/DEFENSE.md.
#
# What it does (running it again is harmless):
#   1. installs Suricata, suricata-update and jq;
#   2. listens on --iface, with the free Emerging Threats Open rules, refreshed daily;
#   3. copies only the alerts into /var/log/suricata/alerts.json (rotated weekly, 4 kept);
#   4. makes a user 'jarvis-reader' whose key (--pc-key, the PC's public key) can do exactly one thing over SSH:
#      read the end of that file. No shell, no forwarding, nothing else.
# On the PC, set in config.yaml:  defense: { suricata_ssh: "jarvis-reader@<this box's address>" }
set -eu

IFACE="" ; PCKEY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --iface) IFACE="$2"; shift 2 ;;
    --pc-key) PCKEY="$2"; shift 2 ;;
    *) echo "unknown option: $1"; exit 1 ;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "Run as root (sudo)."; exit 1; }
[ -n "$IFACE" ] || { echo "Give the network port that receives the mirrored traffic: --iface <name> (see: ip link)"; exit 1; }
ip link show "$IFACE" >/dev/null 2>&1 || { echo "No network port called $IFACE (see: ip link)."; exit 1; }
case "$PCKEY" in
  ssh-ed25519\ *|ssh-rsa\ *|ecdsa-sha2-*) ;;
  *) echo "Give the PC's public key: --pc-key \"ssh-ed25519 AAAA...\" (data\\security\\sensor_id_ed25519.pub on the PC)"; exit 1 ;;
esac

echo "== 1. packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q suricata jq
command -v suricata-update >/dev/null 2>&1 || apt-get install -y -q suricata-update

echo "== 2. interface $IFACE and rules"
YAML=/etc/suricata/suricata.yaml
# the first af-packet interface entry is the one Suricata listens on
sed -i "0,/^\([[:space:]]*\)- interface: .*/s//\1- interface: $IFACE/" "$YAML"
[ -f /etc/default/suricata ] && sed -i "s/^IFACE=.*/IFACE=$IFACE/" /etc/default/suricata
ip link set "$IFACE" up promisc on
suricata-update -q || suricata-update
cat > /etc/cron.daily/jarvis-suricata-rules <<'EOF'
#!/bin/sh
suricata-update -q && (suricatasc -c reload-rules >/dev/null 2>&1 || systemctl reload-or-restart suricata)
EOF
chmod 755 /etc/cron.daily/jarvis-suricata-rules
suricata -T -c "$YAML" >/dev/null || { echo "Suricata rejects its configuration: suricata -T -c $YAML"; exit 1; }
systemctl enable --now suricata
systemctl restart suricata

echo "== 3. alerts only, for JARVIS"
id jarvis-reader >/dev/null 2>&1 || useradd --system --create-home --shell /bin/sh jarvis-reader
touch /var/log/suricata/alerts.json
chown root:jarvis-reader /var/log/suricata/alerts.json
chmod 0640 /var/log/suricata/alerts.json
chmod o+x /var/log/suricata
cat > /usr/local/bin/jarvis-alerts <<'EOF'
#!/bin/sh
# Suricata's eve.json holds every flow, DNS answer and file it sees; JARVIS only needs the alerts.
tail -n0 -F /var/log/suricata/eve.json | jq -c --unbuffered 'select(.event_type == "alert")' >> /var/log/suricata/alerts.json
EOF
chmod 755 /usr/local/bin/jarvis-alerts
cat > /etc/systemd/system/jarvis-alerts.service <<'EOF'
[Unit]
Description=Copy Suricata alerts for JARVIS
After=suricata.service

[Service]
ExecStart=/usr/local/bin/jarvis-alerts
Restart=always

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/logrotate.d/jarvis-alerts <<'EOF'
/var/log/suricata/alerts.json {
    weekly
    rotate 4
    compress
    missingok
    notifempty
    copytruncate
}
EOF
systemctl daemon-reload
systemctl enable --now jarvis-alerts
systemctl restart jarvis-alerts

echo "== 4. read-only key for the PC"
install -d -m 700 -o jarvis-reader -g jarvis-reader /home/jarvis-reader/.ssh
printf 'restrict,command="tail -c 4000000 /var/log/suricata/alerts.json" %s\n' "$PCKEY" > /home/jarvis-reader/.ssh/authorized_keys
chown jarvis-reader:jarvis-reader /home/jarvis-reader/.ssh/authorized_keys
chmod 600 /home/jarvis-reader/.ssh/authorized_keys
passwd -l jarvis-reader >/dev/null 2>&1 || true

ADDR=$(hostname -I 2>/dev/null | awk '{print $1}')
echo
echo "Done. Suricata listens on $IFACE; alerts go to /var/log/suricata/alerts.json."
echo "On the PC, in config.yaml under defense:   suricata_ssh: \"jarvis-reader@${ADDR:-<this box>}\""
echo "Test it: in a browser on any home device, open http://testmynids.org/uid/index.html ; a 'GPL ATTACK_RESPONSE id check returned root' alert should appear within a minute."
