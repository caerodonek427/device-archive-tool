"""
Scanner base class. Each device adapter subclasses this and implements
`iter_candidates()` yielding raw file descriptors, plus `build_record()`
to turn a candidate into a FileRecord ready for the index.

The driver (`run_scan`) handles date filtering, batch bookkeeping, and
progress reporting so adapters stay small.
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Iterator, Optional

from .index import FileRecord, IndexDB


EXT_KIND = {
    # images
    ".jpg": "image", ".jpeg": "image", ".png": "image", ".heic": "image",
    ".heif": "image", ".tif": "image", ".tiff": "image", ".webp": "image",
    ".bmp": "image", ".gif": "image",
    # video
    ".mov": "video", ".mp4": "video", ".m4v": "video", ".3gp": "video",
    ".hevc": "video", ".avi": "video", ".mkv": "video", ".wmv": "video",
    # audio
    ".mp3": "audio", ".m4a": "audio", ".wav": "audio", ".flac": "audio",
    ".aac": "audio", ".ogg": "audio",
    # docs
    ".pdf": "doc", ".doc": "doc", ".docx": "doc", ".xls": "doc",
    ".xlsx": "doc", ".ppt": "doc", ".pptx": "doc", ".txt": "doc",
    ".md": "doc", ".rtf": "doc",
}


def kind_of(ext: str) -> str:
    return EXT_KIND.get(ext.lower(), "other")


@dataclass
class ScanFilter:
    """Caller-supplied filter criteria."""
    since: Optional[datetime] = None         # inclusive lower bound
    until: Optional[datetime] = None         # inclusive upper bound
    kinds: Optional[set[str]] = None         # e.g. {"image", "video"}
    exts: Optional[set[str]] = None          # e.g. {".jpg", ".heic"}
    include_hidden: bool = False
    compute_hash: bool = False               # full-file SHA256
    compute_phash: bool = False              # perceptual hash (images only)
    max_hash_size_mb: int = 0                # 0 = no cap

    def accept_kind(self, kind: str) -> bool:
        return self.kinds is None or kind in self.kinds

    def accept_ext(self, ext: str) -> bool:
        return self.exts is None or ext.lower() in self.exts

    def accept_time(self, iso_ts: Optional[str]) -> bool:
        if iso_ts is None:
            # No time known — let caller decide; default include
            return True
        if self.since and iso_ts < self.since.isoformat():
            return False
        if self.until and iso_ts > self.until.isoformat():
            return False
        return True


ProgressCb = Callable[[str, dict], None]


class Scanner:
    """Abstract device scanner. Subclasses override the hooks below."""

    device_type: str = "unknown"

    def __init__(self, device_id: str, label: str = ""):
        self.device_id = device_id
        self.label = label

    # ---- hooks subclasses must implement --------------------------------

    def probe(self) -> bool:
        """Return True if the device is reachable right now."""
        raise NotImplementedError

    def iter_records(self, flt: ScanFilter) -> Iterator[FileRecord]:
        """Yield FileRecord objects; adapter decides how to walk the device."""
        raise NotImplementedError

    # ---- driver ---------------------------------------------------------

    def run(
        self,
        index: IndexDB,
        flt: ScanFilter,
        progress: Optional[ProgressCb] = None,
        progress_every: int = 500,
    ) -> dict:
        index.register_device(self.device_id, self.device_type, self.label)
        batch_id = index.start_batch(self.device_id, note=f"filter={flt}")
        counters = {
            "scanned": 0, "inserted": 0, "updated": 0, "errors": 0,
            "started": time.time(),
        }

        def _emit(stage: str):
            if progress:
                progress(stage, dict(counters))

        try:
            for rec in self.iter_records(flt):
                counters["scanned"] += 1
                try:
                    result = index.upsert_file(rec, batch_id)
                    if result == "inserted":
                        counters["inserted"] += 1
                    else:
                        counters["updated"] += 1
                except Exception as e:
                    counters["errors"] += 1
                    print(f"[scanner] upsert error: {e}", file=sys.stderr)
                if counters["scanned"] % progress_every == 0:
                    _emit("progress")
            index._conn.commit()
        finally:
            counters["elapsed_sec"] = round(time.time() - counters["started"], 1)
            index.finish_batch(
                batch_id,
                scanned=counters["scanned"],
                inserted=counters["inserted"],
                updated=counters["updated"],
                errors=counters["errors"],
            )
            _emit("done")
        return counters
