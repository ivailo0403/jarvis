# scripts/security_lab

One-time setup for JARVIS's ethical-hacking lab. Full guide: [`docs/SECURITY_LAB.md`](../../docs/SECURITY_LAB.md).

## Order

1. **On Windows** (the home PC):
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\security_lab\install_kali_vm.ps1
   ```
   Installs VirtualBox (asks first), downloads the **official** Kali VirtualBox
   image and verifies its SHA256 against Kali's `SHA256SUMS`, imports it isolated,
   forwards SSH to `127.0.0.1:2222`, and makes JARVIS's SSH key in
   `data/security/`.

2. **Inside the VM** (first boot, log in as `kali`/`kali`):
   ```bash
   sudo bash provision_kali.sh "ssh-ed25519 AAAA...  jarvis-kali-lab"
   ```
   (Paste the contents of `data/security/kali_id_ed25519.pub`.) Makes the
   key-only `jarvis` SSH user, installs the toolkit, sets up DVWA to practise on.

3. **Back in `config.yaml`**: add `security` to `tools.enabled`, set
   `security.enabled: true`, fill the `vm:` block (host `127.0.0.1`, port `2222`,
   user `jarvis`, key `data/security/kali_id_ed25519`).

4. In JARVIS: **"check the lab"** → `lab_status` lists the tools.

## Why it's safe

- Only VirtualBox install + the image download need your go-ahead; nothing else
  touches Windows.
- The image is checksum-verified against Kali's own list before anything runs.
- Every scan JARVIS does is gated (your targets only) and logged in
  `data/security/audit.jsonl`.

## Notes

- **WiFi** capture needs a monitor-mode USB adapter passed through to the VM — see
  the hardware note in `docs/SECURITY_LAB.md`.
- To remove the lab: stop/delete the `JARVIS-Kali-Lab` VM in VirtualBox and set
  `security.enabled: false`.
