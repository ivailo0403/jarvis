#!/usr/bin/env bash
# provision_kali.sh - set up the JARVIS lab user and toolkit INSIDE the Kali VM.
#
# Run it inside the freshly-imported Kali VM:
#     sudo bash provision_kali.sh "ssh-ed25519 AAAA... jarvis-kali-lab"
# (pass JARVIS's public key as the argument, or paste it when asked).
#
# It:
#   - makes a dedicated 'jarvis' SSH user (key-only login) that JARVIS uses,
#   - installs the professional toolkit from Kali's own repositories,
#   - gives 'jarvis' a narrow sudo rule for just the WiFi-capture binaries,
#   - sets up a local practice target (DVWA in Docker) you are allowed to attack,
#   - prints what is installed.
#
# All targets you point the tools at are still gated by JARVIS's authorization gate
# on the Windows side. This only prepares the tools; it decides nothing about targets.

set -euo pipefail
PUBKEY="${1:-}"

if [[ $EUID -ne 0 ]]; then echo "Run with sudo."; exit 1; fi
if [[ -z "$PUBKEY" ]]; then
  read -r -p "Paste JARVIS's public key (contents of kali_id_ed25519.pub): " PUBKEY
fi
[[ "$PUBKEY" == ssh-* ]] || { echo "That does not look like an SSH public key."; exit 1; }

echo "==> Creating the 'jarvis' user (key-only SSH)"
if ! id jarvis >/dev/null 2>&1; then
  useradd -m -s /bin/bash jarvis
fi
install -d -m 700 -o jarvis -g jarvis /home/jarvis/.ssh
echo "$PUBKEY" > /home/jarvis/.ssh/authorized_keys
chown jarvis:jarvis /home/jarvis/.ssh/authorized_keys
chmod 600 /home/jarvis/.ssh/authorized_keys
install -d -m 755 -o jarvis -g jarvis /home/jarvis/work

echo "==> Hardening SSH (key-only, no passwords)"
sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sed -i 's/^#\?PermitRootLogin.*/PermitRootLogin no/' /etc/ssh/sshd_config
systemctl enable ssh >/dev/null 2>&1 || true
systemctl restart ssh || service ssh restart || true

echo "==> Updating package lists"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y

echo "==> Installing the toolkit (this takes a while)"
# Core pentest + reverse-engineering tools. Most ship in kali-linux-default already.
PKGS=(nmap metasploit-framework sqlmap hashcat wireshark tshark aircrack-ng \
      radare2 jadx ghidra nikto hydra john seclists)
apt-get install -y "${PKGS[@]}" || {
  echo "Some packages failed; installing one by one so the rest still land."
  for p in "${PKGS[@]}"; do apt-get install -y "$p" || echo "  (skipped $p)"; done
}
# rockyou wordlist (shipped gzipped)
[[ -f /usr/share/wordlists/rockyou.txt ]] || gunzip -k /usr/share/wordlists/rockyou.txt.gz 2>/dev/null || true

echo "==> Narrow sudo rule for WiFi capture only (nothing else)"
cat > /etc/sudoers.d/jarvis-wifi <<'SUDO'
# JARVIS may run only these, only for testing your OWN WiFi (authorization is enforced host-side).
jarvis ALL=(root) NOPASSWD: /usr/sbin/airmon-ng, /usr/bin/airodump-ng, /usr/sbin/airodump-ng, /usr/bin/aircrack-ng
SUDO
chmod 440 /etc/sudoers.d/jarvis-wifi

echo "==> Practice target: DVWA (Damn Vulnerable Web App) in Docker on the host-only net"
if ! command -v docker >/dev/null 2>&1; then apt-get install -y docker.io || true; fi
if command -v docker >/dev/null 2>&1; then
  systemctl enable --now docker >/dev/null 2>&1 || true
  docker rm -f dvwa >/dev/null 2>&1 || true
  docker run -d --name dvwa --restart unless-stopped -p 127.0.0.1:8080:80 vulnerables/web-dvwa >/dev/null 2>&1 \
    && echo "   DVWA is at http://127.0.0.1:8080 inside the VM (login admin/password; it is yours to attack)." \
    || echo "   (DVWA image not pulled - do it later: docker run -d --name dvwa -p 127.0.0.1:8080:80 vulnerables/web-dvwa)"
fi

echo ""
echo "==> Installed:"
for t in nmap msfconsole sqlmap hashcat aircrack-ng tshark r2 jadx ghidraRun nikto hydra john; do
  printf "   %-14s " "$t"; command -v "$t" >/dev/null && echo "ok" || echo "MISSING"
done
echo ""
echo "Done. From Windows:  ssh -i data/security/kali_id_ed25519 -p 2222 jarvis@127.0.0.1 'echo ok'"
