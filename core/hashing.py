"""
Hashing helpers.

sha256_of_file: streaming full-file hash, safe for multi-GB videos.
phash_of_image: optional 64-bit perceptual hash (Pillow required).
                Returns a 16-char hex string; Hamming distance <=8 is
                usually "same image modulo compression/rotation".
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional

try:
    from PIL import Image  # type: ignore
    _HAS_PIL = True
except Exception:
    _HAS_PIL = False


def sha256_of_file(path: Path, chunk: int = 1 << 20) -> Optional[str]:
    """Stream-hash a file. Returns hex digest or None on read error."""
    try:
        h = hashlib.sha256()
        with path.open("rb") as f:
            while True:
                buf = f.read(chunk)
                if not buf:
                    break
                h.update(buf)
        return h.hexdigest()
    except OSError:
        return None


def phash_of_image(path: Path) -> Optional[str]:
    """
    Simple aHash / dHash hybrid good enough for "same photo resized/recompressed".
    Not as robust as imagehash.phash (DCT-based), but zero extra deps.
    """
    if not _HAS_PIL:
        return None
    try:
        with Image.open(path) as img:
            g = img.convert("L").resize((9, 8), Image.BILINEAR)
            pixels = list(g.getdata())
            # dHash: each bit = (left < right)
            bits = []
            for row in range(8):
                for col in range(8):
                    left = pixels[row * 9 + col]
                    right = pixels[row * 9 + col + 1]
                    bits.append(1 if left < right else 0)
            value = 0
            for b in bits:
                value = (value << 1) | b
            return f"{value:016x}"
    except Exception:
        return None


def hamming(h1: str, h2: str) -> int:
    """Hamming distance between two hex-encoded hashes. -1 if invalid."""
    try:
        return bin(int(h1, 16) ^ int(h2, 16)).count("1")
    except (ValueError, TypeError):
        return -1
