"""
Windows local-disk adapter. Walks one or more roots with junction/reparse-point
guard logic copied from iphone_scan v2 (the hard-won version — don't simplify).
"""
from __future__ import annotations

import datetime as dt
import os
import platform
import string
from pathlib import Path
from typing import Iterable, Iterator, Optional

from core.hashing import phash_of_image, sha256_of_file
from core.index import FileRecord
from core.metadata import (
    effective_time,
    read_image_exif,
    read_video_meta,
)
from core.scanner import Scanner, ScanFilter, kind_of


# These came from iphone_scan v2 after multiple burns around junction loops.
SKIP_DIR_NAMES = {
    "$recycle.bin", "system volume information", "windows", "windows.old",
    "$windows.~bt", "$windows.~ws", "programdata", "program files",
    "program files (x86)", "appdata",
    "documents and settings", "local settings", "application data",
    "recent", "sendto", "printhood", "nethood", "templates", "cookies",
    "my documents",
    "node_modules", ".git", ".svn", ".hg",
    ".gradle", ".m2", ".android", ".cache", ".venv", "venv", "env",
    "__pycache__", "build", "out", "target", "dist", ".idea", ".vscode",
    ".tox", ".pytest_cache", ".mypy_cache",
}
WIN_LEGACY_JUNCTIONS = {
    "all users", "default user", "my documents",
    "application data", "local settings", "cookies",
    "nethood", "printhood", "recent", "sendto", "templates",
    "documents and settings",
}
HIDDEN_DIRS_ALWAYS_SKIP = {
    ".spotlight-v100", ".fseventsd", ".documentrevisions-v100",
    ".temporaryitems", ".trashes", ".apdisk", ".vol",
    ".local", ".config", ".cache",
    ".zsh_sessions", ".bash_sessions",
}
MAX_PATH_DEPTH = 25


def default_windows_roots() -> list[Path]:
    roots: list[Path] = []
    for letter in string.ascii_uppercase:
        p = Path(f"{letter}:/")
        try:
            if p.exists():
                roots.append(p)
        except OSError:
            pass
    return roots


def _iter_files(
    roots: Iterable[Path], include_hidden: bool = False
) -> Iterator[Path]:
    for root in roots:
        root_str = str(root)
        root_depth = root_str.count(os.sep)
        try:
            walker = os.walk(root, followlinks=False, onerror=lambda e: None)
        except TypeError:
            walker = os.walk(root, followlinks=False)
        for dirpath, dirnames, filenames in walker:
            depth = dirpath.count(os.sep) - root_depth
            if depth >= MAX_PATH_DEPTH:
                dirnames[:] = []
                continue
            segs = [
                s.lower()
                for s in dirpath.replace("/", "\\").split("\\")
                if s
            ]
            if any(s in SKIP_DIR_NAMES for s in segs):
                dirnames[:] = []
                continue
            if any(s in WIN_LEGACY_JUNCTIONS for s in segs):
                dirnames[:] = []
                continue
            if any(s in HIDDEN_DIRS_ALWAYS_SKIP for s in segs):
                dirnames[:] = []
                continue
            pruned = []
            for d in dirnames:
                low = d.lower()
                if low in SKIP_DIR_NAMES or low in WIN_LEGACY_JUNCTIONS:
                    continue
                if low in HIDDEN_DIRS_ALWAYS_SKIP:
                    continue
                if low.startswith(".") and not include_hidden:
                    continue
                full = os.path.join(dirpath, d)
                if len(full) > 240:
                    continue
                pruned.append(d)
            dirnames[:] = pruned
            for name in filenames:
                if (
                    not include_hidden
                    and name.startswith(".")
                    and name.lower() not in (".ds_store",)
                ):
                    continue
                full = os.path.join(dirpath, name)
                if len(full) > 240:
                    continue
                yield Path(full)


class WindowsScanner(Scanner):
    device_type = "windows"

    def __init__(
        self,
        device_id: Optional[str] = None,
        label: str = "",
        roots: Optional[list[Path]] = None,
    ):
        super().__init__(
            device_id=device_id or f"windows:{platform.node() or 'local'}",
            label=label or platform.node(),
        )
        self.roots = roots or default_windows_roots()

    def probe(self) -> bool:
        return platform.system().lower() == "windows"

    def iter_records(self, flt: ScanFilter) -> Iterator[FileRecord]:
        for path in _iter_files(self.roots, include_hidden=flt.include_hidden):
            ext = path.suffix.lower()
            kind = kind_of(ext)
            if not flt.accept_kind(kind):
                continue
            if not flt.accept_ext(ext):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            mtime_iso = dt.datetime.fromtimestamp(st.st_mtime).isoformat(
                timespec="seconds"
            )
            ctime_iso = dt.datetime.fromtimestamp(st.st_ctime).isoformat(
                timespec="seconds"
            )
            exif_time = None
            make = model = ""
            if kind == "image":
                md = read_image_exif(path)
                exif_time = md.get("exif_time")
                make = md.get("make", "")
                model = md.get("model", "")
            elif kind == "video":
                md = read_video_meta(path)
                exif_time = md.get("exif_time")
                make = md.get("make", "")
                model = md.get("model", "")
            eff = effective_time(exif_time, mtime_iso)
            if not flt.accept_time(eff):
                continue

            sha = None
            phash = None
            size_cap = flt.max_hash_size_mb * 1024 * 1024
            if flt.compute_hash and (size_cap == 0 or st.st_size <= size_cap):
                sha = sha256_of_file(path)
            if flt.compute_phash and kind == "image":
                phash = phash_of_image(path)

            yield FileRecord(
                device_id=self.device_id,
                source_path=str(path),
                file_name=path.name,
                ext=ext,
                size_bytes=st.st_size,
                sha256=sha,
                phash=phash,
                exif_time=exif_time,
                mtime=mtime_iso,
                ctime=ctime_iso,
                effective_time=eff,
                make=make,
                model=model,
                kind=kind,
            )
