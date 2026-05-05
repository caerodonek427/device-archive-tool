"""
Metadata extraction: EXIF for images, hachoir for video.

Falls back silently when optional deps are missing. All timestamps are
normalized to ISO-8601 strings to match the SQLite index schema.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Optional

try:
    from PIL import Image, ExifTags  # type: ignore
    _HAS_PIL = True
except Exception:
    _HAS_PIL = False

try:
    from hachoir.parser import createParser  # type: ignore
    from hachoir.metadata import extractMetadata  # type: ignore
    _HAS_HACHOIR = True
except Exception:
    _HAS_HACHOIR = False


_DATE_KEYS_IMAGE = ("DateTimeOriginal", "DateTimeDigitized", "DateTime")


def _to_iso(value: object) -> Optional[str]:
    if not value:
        return None
    s = str(value).strip()
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M:%S.%f"):
        try:
            return dt.datetime.strptime(
                s.split("+")[0].split("Z")[0], fmt
            ).isoformat(timespec="seconds")
        except ValueError:
            continue
    return None


def read_image_exif(path: Path) -> dict:
    out = {"exif_time": None, "make": "", "model": ""}
    if not _HAS_PIL:
        return out
    try:
        with Image.open(path) as img:
            exif = img.getexif() if hasattr(img, "getexif") else None
            if not exif:
                return out
            data = {}
            for tag_id, val in exif.items():
                tag = ExifTags.TAGS.get(tag_id, tag_id)
                data[tag] = val
            out["make"] = str(data.get("Make", "") or "").strip()
            out["model"] = str(data.get("Model", "") or "").strip()
            for key in _DATE_KEYS_IMAGE:
                if key in data:
                    iso = _to_iso(data.get(key))
                    if iso:
                        out["exif_time"] = iso
                        break
    except Exception:
        pass
    return out


_HACHOIR_APPLE_HINTS = ("apple", "iphone", "com.apple")


def read_video_meta(path: Path) -> dict:
    out = {"exif_time": None, "make": "", "model": ""}
    if not _HAS_HACHOIR:
        return out
    parser = None
    try:
        parser = createParser(str(path))
        if not parser:
            return out
        meta = extractMetadata(parser)
        if not meta:
            return out
        try:
            created = meta.get("creation_date")
            if created:
                parsed = None
                if isinstance(created, dt.datetime):
                    parsed = created
                else:
                    try:
                        parsed = dt.datetime.fromisoformat(str(created))
                    except Exception:
                        parsed = None
                # Reject QuickTime epoch sentinel (1904-01-01) and any
                # suspiciously old date — these come from mp4s whose
                # creation_date was never actually set.
                if parsed and parsed.year >= 1990:
                    out["exif_time"] = parsed.isoformat(timespec="seconds")
        except (ValueError, KeyError):
            pass
        text = ""
        try:
            text = "\n".join(meta.exportPlaintext())
        except Exception:
            pass
        low = text.lower()
        if any(h in low for h in _HACHOIR_APPLE_HINTS):
            out["make"] = "Apple"
            out["model"] = out["model"] or "iPhone?"
        if not out["exif_time"]:
            m = re.search(
                r"(20\d{2})[-:/](\d{2})[-:/](\d{2})[ T](\d{2}):(\d{2}):(\d{2})", text
            )
            if m:
                try:
                    out["exif_time"] = dt.datetime(
                        *[int(x) for x in m.groups()]
                    ).isoformat(timespec="seconds")
                except ValueError:
                    pass
    except Exception:
        pass
    finally:
        if parser is not None:
            try:
                parser.close()
            except Exception:
                pass
    return out


def effective_time(exif_time: Optional[str], mtime_iso: Optional[str]) -> Optional[str]:
    """Pick the best-guess timestamp: EXIF beats mtime."""
    return exif_time or mtime_iso


def has_pil() -> bool:
    return _HAS_PIL


def has_hachoir() -> bool:
    return _HAS_HACHOIR
