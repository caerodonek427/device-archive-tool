"""
Android adapter — walk /sdcard via ADB without root.

Strategy:
  - `adb devices` to find the first device in state=device
  - `adb shell find /sdcard -type f -printf '%s|%T@|%p\n'` to get size,
    mtime (epoch seconds.ns), and path in a single call.
  - Falls back to a slower `find ... -exec stat` if -printf is missing
    (busybox on older Androids doesn't support -printf).

EXIF is not read for Phase 2 — that would require `adb pull` on every
hit. Keeping this adapter fast and non-invasive; mtime is good enough
to timestamp a scan.
"""
from __future__ import annotations

import datetime as dt
import shutil
import subprocess
from typing import Iterator, Optional

from core.index import FileRecord
from core.scanner import Scanner, ScanFilter, kind_of


ANDROID_ROOTS = ["/sdcard"]  # covers DCIM, Pictures, Download, WhatsApp, etc.


def _adb_path() -> str:
    p = shutil.which("adb")
    if p:
        return p
    # Fallback to known location on this dev machine
    fallback = r"D:\platform-tools\adb.exe"
    import os
    if os.path.exists(fallback):
        return fallback
    raise RuntimeError("adb not found on PATH; install platform-tools")


def _run(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace",
        )
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def _parse_printf_line(line: str) -> Optional[tuple[int, float, str]]:
    """Parse '<size>|<epoch>|<path>' (path may contain |, we only split twice)."""
    parts = line.split("|", 2)
    if len(parts) != 3:
        return None
    try:
        size = int(parts[0])
        epoch = float(parts[1])
        path = parts[2].rstrip("\r\n")
        return size, epoch, path
    except ValueError:
        return None


class AndroidScanner(Scanner):
    device_type = "android"

    def __init__(self, device_id: Optional[str] = None, label: str = "",
                 serial: Optional[str] = None):
        self.serial = serial
        super().__init__(
            device_id=device_id or f"android:{serial or 'auto'}",
            label=label,
        )

    def _adb_args(self) -> list[str]:
        base = [_adb_path()]
        if self.serial:
            base += ["-s", self.serial]
        return base

    def probe(self) -> bool:
        try:
            adb = _adb_path()
        except RuntimeError:
            return False
        rc, out, _ = _run([adb, "devices"])
        if rc != 0:
            return False
        lines = out.strip().splitlines()[1:]  # drop "List of devices"
        for ln in lines:
            parts = ln.split()
            if len(parts) >= 2 and parts[1] == "device":
                if self.serial is None:
                    self.serial = parts[0]
                    self.device_id = f"android:{self.serial}"
                return True
        return False

    def iter_records(self, flt: ScanFilter) -> Iterator[FileRecord]:
        if not self.probe():
            raise RuntimeError("no Android device in state=device")

        if not self.label:
            rc, out, _ = _run(self._adb_args() + [
                "shell", "getprop", "ro.product.model"
            ])
            if rc == 0:
                self.label = out.strip() or self.serial or ""

        for root in ANDROID_ROOTS:
            yield from self._walk(root, flt)

    def _walk(self, root: str, flt: ScanFilter) -> Iterator[FileRecord]:
        # Try -printf first (GNU find / toybox on modern Android supports it).
        cmd = self._adb_args() + [
            "shell",
            f"find {root} -type f -printf '%s|%T@|%p\\n' 2>/dev/null",
        ]
        rc, out, _ = _run(cmd, timeout=600)
        used_printf = True
        if rc != 0 or not out.strip():
            used_printf = False
            # Fallback: stat each file. Much slower — do a listing then stat.
            cmd = self._adb_args() + [
                "shell",
                f"find {root} -type f 2>/dev/null",
            ]
            rc, out, _ = _run(cmd, timeout=600)
            if rc != 0:
                return

        if used_printf:
            for line in out.splitlines():
                parsed = _parse_printf_line(line)
                if parsed is None:
                    continue
                size, epoch, path = parsed
                rec = self._make_record(path, size, epoch, flt)
                if rec is not None:
                    yield rec
        else:
            # Slow path: stat each file individually.
            paths = [p.strip() for p in out.splitlines() if p.strip()]
            for path in paths:
                rc2, out2, _ = _run(
                    self._adb_args() + ["shell", f"stat -c '%s|%Y' '{path}'"]
                )
                if rc2 != 0:
                    continue
                parts = out2.strip().split("|")
                if len(parts) != 2:
                    continue
                try:
                    size = int(parts[0])
                    epoch = float(parts[1])
                except ValueError:
                    continue
                rec = self._make_record(path, size, epoch, flt)
                if rec is not None:
                    yield rec

    def _make_record(
        self, path: str, size: int, epoch: float, flt: ScanFilter
    ) -> Optional[FileRecord]:
        import posixpath
        name = posixpath.basename(path)
        ext = posixpath.splitext(name)[1].lower()
        kind = kind_of(ext)
        if not flt.accept_kind(kind):
            return None
        if not flt.accept_ext(ext):
            return None
        try:
            mtime_iso = dt.datetime.fromtimestamp(epoch).isoformat(timespec="seconds")
        except (OSError, ValueError):
            mtime_iso = None
        eff = mtime_iso
        if not flt.accept_time(eff):
            return None
        return FileRecord(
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
