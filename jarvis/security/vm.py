"""Talk to the Kali Linux lab VM over SSH.

Every security tool runs *inside* the VM, never on the Windows host. This module is the only
way in: it builds an ssh/scp command to the VM described in config under ``security.vm`` and
runs it. The VM is created and locked down by scripts/security_lab (its own user, key-only
SSH, host-only networking). If the VM is not configured or not reachable, the tools say so
plainly instead of falling back to the host.

config.yaml:
  security:
    enabled: true
    vm:
      host: 127.0.0.1      # host-only or NAT-forwarded address of the Kali VM
      port: 22
      user: jarvis
      key: data/security/kali_id_ed25519   # the private key the installer made (kept in data/)
      workspace: /home/jarvis/work         # where files copied in for analysis land
      connect_timeout: 10
"""

from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path


class VMError(RuntimeError):
    pass


@dataclass
class VM:
    host: str
    port: int
    user: str
    key: Path
    workspace: str
    connect_timeout: int = 10

    @classmethod
    def from_cfg(cls, ctx) -> "VM":
        sec = (ctx.cfg.get("security") or {}) if hasattr(ctx, "cfg") else {}
        vm = (sec.get("vm") or {})
        if not sec.get("enabled") or not vm.get("host"):
            raise VMError(
                "The Kali lab VM is not set up yet. Run scripts/security_lab to install it, then "
                "fill in the security: block in config.yaml. Nothing was run.")
        key = Path(vm.get("key", "data/security/kali_id_ed25519")).expanduser()
        if not key.is_absolute():
            from ..config import PROJECT_DIR

            key = PROJECT_DIR / key
        return cls(host=vm["host"], port=int(vm.get("port", 22)), user=vm.get("user", "jarvis"),
                   key=key, workspace=vm.get("workspace", "/home/jarvis/work"),
                   connect_timeout=int(vm.get("connect_timeout", 10)))

    def _ssh_base(self) -> list[str]:
        return [
            "ssh", "-i", str(self.key), "-p", str(self.port),
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"ConnectTimeout={self.connect_timeout}",
            f"{self.user}@{self.host}",
        ]

    def run(self, argv: list[str] | str, timeout: int = 300) -> tuple[int, str]:
        """Run a command in the VM. argv as a list is quoted safely; a string is run as given."""
        cmd = argv if isinstance(argv, str) else " ".join(shlex.quote(str(a)) for a in argv)
        full = self._ssh_base() + [cmd]
        try:
            r = subprocess.run(full, capture_output=True, text=True, timeout=min(int(timeout), 3600),
                               encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return 127, "ssh was not found on this PC. The Kali lab needs an SSH client (OpenSSH)."
        except subprocess.TimeoutExpired:
            return 124, f"Timed out after {timeout}s inside the VM."
        out = (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr else "")
        return r.returncode, out.strip()

    def put(self, local: Path, name: str | None = None) -> str:
        """Copy a host file into the VM workspace. Returns the remote path."""
        local = Path(local)
        remote = f"{self.workspace.rstrip('/')}/{name or local.name}"
        self.run(["mkdir", "-p", self.workspace], timeout=30)
        scp = [
            "scp", "-i", str(self.key), "-P", str(self.port),
            "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"ConnectTimeout={self.connect_timeout}",
            str(local), f"{self.user}@{self.host}:{remote}",
        ]
        try:
            r = subprocess.run(scp, capture_output=True, text=True, timeout=600,
                               encoding="utf-8", errors="replace")
        except FileNotFoundError:
            raise VMError("scp was not found on this PC. The Kali lab needs an SSH client (OpenSSH).")
        if r.returncode != 0:
            raise VMError(f"Could not copy the file into the VM: {(r.stderr or r.stdout).strip()}")
        return remote

    def alive(self) -> bool:
        rc, _ = self.run("echo ok", timeout=self.connect_timeout + 5)
        return rc == 0
