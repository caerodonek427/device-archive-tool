#!/usr/bin/env python3
"""
merge_to_main.py — 把 mac 端扫出的 db 合并到主 archive.db.

用法:
    python portable_mbp/merge_to_main.py <path-to-scan-output.db>
    python portable_mbp/merge_to_main.py <path-to-scan-output.db> --main data/archive.db

行为:
- 把 source 的 devices / files / scan_batches 三表全部 UPSERT 到目标
- UNIQUE(device_id, source_path) 冲突时: 更新 last_seen 和 scan_batch
- 不修改 source,只读
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path


def merge(src_path: Path, dst_path: Path) -> dict:
    if not src_path.exists():
        raise SystemExit(f"source not found: {src_path}")
    if not dst_path.exists():
        raise SystemExit(f"dest not found: {dst_path}")

    src = sqlite3.connect(str(src_path))
    src.row_factory = sqlite3.Row
    dst = sqlite3.connect(str(dst_path))

    stats = {"devices": 0, "files_new": 0, "files_updated": 0, "batches": 0}

    # 1. devices
    for r in src.execute("SELECT * FROM devices"):
        existing = dst.execute(
            "SELECT device_id FROM devices WHERE device_id = ?", (r["device_id"],)
        ).fetchone()
        if existing:
            dst.execute(
                "UPDATE devices SET last_seen=?, label=COALESCE(NULLIF(?,''),label) WHERE device_id=?",
                (r["last_seen"], r["label"] or "", r["device_id"]),
            )
        else:
            dst.execute(
                "INSERT INTO devices (device_id, device_type, label, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?, ?)",
                (r["device_id"], r["device_type"], r["label"],
                 r["first_seen"], r["last_seen"]),
            )
            stats["devices"] += 1

    # 2. scan_batches (原样复制,id 不会撞因为是 ISO timestamp)
    for r in src.execute("SELECT * FROM scan_batches"):
        exists = dst.execute(
            "SELECT batch_id FROM scan_batches WHERE batch_id = ?", (r["batch_id"],)
        ).fetchone()
        if not exists:
            dst.execute(
                "INSERT INTO scan_batches (batch_id, device_id, started_at, finished_at, "
                "scanned, inserted, updated, errors, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (r["batch_id"], r["device_id"], r["started_at"], r["finished_at"],
                 r["scanned"], r["inserted"], r["updated"], r["errors"], r["note"]),
            )
            stats["batches"] += 1

    # 3. files (最大量,按 UNIQUE 冲突处理)
    for r in src.execute("SELECT * FROM files"):
        existing = dst.execute(
            "SELECT id FROM files WHERE device_id = ? AND source_path = ?",
            (r["device_id"], r["source_path"]),
        ).fetchone()
        if existing:
            dst.execute(
                """UPDATE files SET
                    file_name=?, ext=?, size_bytes=?, sha256=?, phash=?,
                    exif_time=?, mtime=?, ctime=?, effective_time=?,
                    make=?, model=?, kind=?, scan_batch=?, last_seen=?, deleted=0
                   WHERE id=?""",
                (r["file_name"], r["ext"], r["size_bytes"], r["sha256"], r["phash"],
                 r["exif_time"], r["mtime"], r["ctime"], r["effective_time"],
                 r["make"], r["model"], r["kind"], r["scan_batch"], r["last_seen"],
                 existing[0]),
            )
            stats["files_updated"] += 1
        else:
            dst.execute(
                """INSERT INTO files (
                    device_id, source_path, file_name, ext, size_bytes, sha256, phash,
                    exif_time, mtime, ctime, effective_time, make, model, kind,
                    scan_batch, first_seen, last_seen, deleted
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (r["device_id"], r["source_path"], r["file_name"], r["ext"],
                 r["size_bytes"], r["sha256"], r["phash"],
                 r["exif_time"], r["mtime"], r["ctime"], r["effective_time"],
                 r["make"], r["model"], r["kind"],
                 r["scan_batch"], r["first_seen"], r["last_seen"], r["deleted"]),
            )
            stats["files_new"] += 1

    dst.commit()
    src.close()
    dst.close()
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description="Merge archive_mini.db into main archive.db")
    ap.add_argument("source", help="Path to archive_mini.db (from mini)")
    ap.add_argument("--main", default=str(Path(__file__).resolve().parent.parent / "data" / "archive.db"),
                    help="Main archive.db path")
    args = ap.parse_args(argv)

    src = Path(args.source).expanduser().resolve()
    dst = Path(args.main).expanduser().resolve()

    print(f"source : {src}  ({src.stat().st_size // 1024} KB)")
    print(f"dest   : {dst}  ({dst.stat().st_size // 1024} KB)")
    print()

    stats = merge(src, dst)

    print("=" * 50)
    print(f"  devices new   : {stats['devices']}")
    print(f"  batches new   : {stats['batches']}")
    print(f"  files new     : {stats['files_new']}")
    print(f"  files updated : {stats['files_updated']}")
    print("=" * 50)
    print()
    print(f"合并完成! 新 dest size: {dst.stat().st_size // 1024} KB")


if __name__ == "__main__":
    sys.exit(main())
