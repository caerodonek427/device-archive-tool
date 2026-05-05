"""
macOS adapter — walk a remote Mac over SSH.

Uses the system's `ssh` binary (no paramiko). Keys must be set up ahead
of time (ssh-copy-id to the target Mac). The adapter shells out to:

    ssh <host> "find <roots> -type f -print0 | xargs -0 stat -f '%z|%m|%N'"

macOS BSD `stat -f '%z|%m|%N'` gives size / mtime-epoch / path in one
shot, avoiding per-file round-trips.

Remote Macs covered so far in this repo:
  - Mac mini 2012 at 10.243.90.221 (Catalina, Screen Sharing + SSH)

Roots default to ~/Pictures ~/Downloads ~/Desktop ~/Documents. Override
with scanner.roots = [...].
"""
from __future__ import annotations

import datetime as dt
import shutil
import subprocess
from typing import Iterator, Optional

from core.index import FileRecord
from core.scanner import Scanner, ScanFilter, kind_of


DEFAULT_MAC_ROOTS = [
    "~/Pictures",
    "~/Downloads",
    "~/Desktop",
    "~/Documents",
]


class MacOSScanner(Scanner):
    device_type = "macos"

    def __init__(
        self,
        host: str,
        user: Optional[str] = None,
        device_id: Optional[str] = None,
        label: str = "",
        roots: Optional[list[str]] = None,
        ssh_key: Optional[str] = None,
    ):
        self.host = host
        self.user = user
        self.roots = roots or list(DEFAULT_MAC_ROOTS)
        self.ssh_key = ssh_key
        target = f"{user}@{host}" if user else host
        super().__init__(
            device_id=device_id or f"macos:{host}",
            label=label or host,
        )
        self.target = target

    def _ssh_cmd(self, remote_cmd: str, timeout: int = 600) -> tuple[int, str, str]:
        ssh = shutil.which("ssh") or "ssh"
        args = [ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
        if self.ssh_key:
            args += ["-i", self.ssh_key]
        args += [self.target, remote_cmd]
        try:
            p = subprocess.run(
                args, capture_output=True, text=True, timeout=timeout,
                encoding="utf-8", errors="replace",
            )
            return p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired:
            return 124, "", "timeout"

    def probe(self) -> bool:
        rc, _, _ = self._ssh_cmd("uname -s", timeout=15)
        return rc == 0

    def iter_records(self, flt: ScanFilter) -> Iterator[FileRecord]:
        roots_expr = " ".join(self._quote(r) for r in self.roots)
        # BSD stat on macOS: -f '%z|%m|%N'
        # Use find -print0 | xargs -0 to survive spaces/newlines in filenames.
        remote = (
            f"find {roots_expr} -type f -print0 2>/dev/null | "
            f"xargs -0 -n 100 stat -f '%z|%m|%N' 2>/dev/null"
        )
        rc, out, err = self._ssh_cmd(remote, timeout=1800)
        if rc != 0 and not out:
            raise RuntimeError(f"ssh find failed: {err.strip()}")
        for line in out.splitlines():
            parts = line.split("|", 2)
            if len(parts) != 3:
                continue
            try:
                size = int(parts[0])
                epoch = float(parts[1])
            except ValueError:
                continue
            path = parts[2].rstrip("\r\n")
            import posixpath
            name = posixpath.basename(path)
            ext = posixpath.splitext(name)[1].lower()
            kind = kind_of(ext)
            if not flt.accept_kind(kind):
                continue
            if not flt.accept_ext(ext):
                continue
            try:
                mtime_iso = dt.datetime.fromtimestamp(epoch).isoformat(timespec="seconds")
            except (OSError, ValueError):
                mtime_iso = None
            eff = mtime_iso
            if not flt.accept_time(eff):
                continue
            yield FileRecord(
                device_id=self.device_id,
                source_path=path,
                file_name=name,
                ext=ext,
                size_bytes=size,
                exif_time=None,
                mtime=mtime_iso,
                ctime=mtime_iso,
                effective_time=eff,
                kind=kind,
            )

    @staticmethod
    def _quote(s: str) -> str:
        # Paths may contain ~ which we want expanded remotely, so don't wrap
        # in single quotes that would block expansion. Use escaped spaces.
        return s.replace(" ", r"\ ")
