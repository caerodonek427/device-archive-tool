#!/usr/bin/env python3
"""
scan_mini.py — mini 本地自扫工具 (Python 3.8+ 兼容).

从 ~/Pictures / ~/Downloads / ~/Desktop / ~/Documents 扫全部文件,
写入独立 SQLite (./archive_mini.db), 之后传回 Win 合并。

独立脚本,零外部依赖,只用标准库。兼容 macOS Catalina 10.15.8 的 Python 3.8。
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import platform
import socket
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, List, Optional, Tuple


# ---- schema (和主 device_archive_tool 对齐) --------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    device_id    TEXT PRIMARY KEY,
    device_type  TEXT NOT NULL,
    label        TEXT,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id     TEXT NOT NULL,
    source_path   TEXT NOT NULL,
    file_name     TEXT NOT NULL,
    ext           TEXT,
    size_bytes    INTEGER,
    sha256        TEXT,
    phash         TEXT,
    exif_time     TEXT,
    mtime         TEXT,
    ctime         TEXT,
    effective_time TEXT,
    make          TEXT,
    model         TEXT,
    kind          TEXT,
    scan_batch    TEXT NOT NULL,
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    deleted       INTEGER NOT NULL DEFAULT 0,
    UNIQUE(device_id, source_path)
);

CREATE INDEX IF NOT EXISTS idx_files_effective_time ON files(effective_time);
CREATE INDEX IF NOT EXISTS idx_files_device ON files(device_id);
CREATE INDEX IF NOT EXISTS idx_files_sha256 ON files(sha256);
CREATE INDEX IF NOT EXISTS idx_files_kind ON files(kind);
CREATE INDEX IF NOT EXISTS idx_files_ext ON files(ext);

CREATE TABLE IF NOT EXISTS scan_batches (
    batch_id     TEXT PRIMARY KEY,
    device_id    TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    scanned      INTEGER DEFAULT 0,
    inserted     INTEGER DEFAULT 0,
    updated      INTEGER DEFAULT 0,
    errors       INTEGER DEFAULT 0,
    note         TEXT
);
"""


EXT_KIND = {
    ".jpg": "image", ".jpeg": "image", ".png": "image", ".heic": "image",
    ".heif": "image", ".tif": "image", ".tiff": "image", ".webp": "image",
    ".bmp": "image", ".gif": "image",
    ".mov": "video", ".mp4": "video", ".m4v": "video", ".3gp": "video",
    ".hevc": "video", ".avi": "video", ".mkv": "video", ".wmv": "video",
    ".mp3": "audio", ".m4a": "audio", ".wav": "audio", ".flac": "audio",
    ".aac": "audio", ".ogg": "audio",
    ".pdf": "doc", ".doc": "doc", ".docx": "doc", ".xls": "doc",
    ".xlsx": "doc", ".ppt": "doc", ".pptx": "doc", ".txt": "doc",
    ".md": "doc", ".rtf": "doc", ".pages": "doc", ".numbers": "doc",
    ".keynote": "doc",
}


# macOS 系统目录黑名单 — 不进这些里递归
SKIP_DIR_NAMES = {
    "library", ".spotlight-v100", ".fseventsd", ".documentrevisions-v100",
    ".temporaryitems", ".trashes", ".apdisk", ".vol",
    ".cache", ".local", ".config", ".npm", ".gradle", ".m2", ".android",
    "node_modules", ".git", ".svn", ".hg", "__pycache__",
    ".venv", "venv", "env",
    # macOS 用户常见大块垃圾
    "parallels",             # VM 镜像 (139 GB,没意义)
    "derivedata",            # Xcode 构建产物
    "pods",                  # CocoaPods
}

# 按目录名后缀黑名单 (不区分大小写)
SKIP_DIR_SUFFIXES = (
    ".app",                  # macOS 应用包 (内部都是代码资源)
    ".photoslibrary",        # Photos 相册库 (内部缩略图)
    ".migratedphotolibrary", # iPhoto 迁移相册
    ".photolibrary",         # iPhoto 老格式
    ".framework",            # 框架包
    ".bundle",               # Bundle 包
    ".xcodeproj",            # Xcode 工程包
    ".xcworkspace",          # Xcode workspace
    ".pvm", ".hdd",          # Parallels VM 镜像
)

# 按路径片段匹配黑名单 (出现即跳)
SKIP_PATH_KEYWORDS = (
    "honorbrowser",          # 荣耀浏览器源码包 (65K 文件没归档价值)
    "chromium_",             # Chromium 源码
)

MAX_PATH_DEPTH = 20


def _now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def kind_of(ext: str) -> str:
    return EXT_KIND.get(ext.lower(), "other")


def iter_files(roots: List[Path], include_hidden: bool = False) -> Iterator[Path]:
    for root in roots:
        root = root.expanduser().resolve()
        if not root.exists():
            print(f"[warn] root not found: {root}", file=sys.stderr)
            continue
        root_str = str(root)
        root_depth = root_str.count(os.sep)
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            depth = dirpath.count(os.sep) - root_depth
            if depth >= MAX_PATH_DEPTH:
                dirnames[:] = []
                continue
            segs = [s.lower() for s in dirpath.split(os.sep) if s]
            if any(s in SKIP_DIR_NAMES for s in segs):
                dirnames[:] = []
                continue
            # 后缀黑名单: segs 里任一段以禁止后缀结尾
            if any(seg.endswith(SKIP_DIR_SUFFIXES) for seg in segs):
                dirnames[:] = []
                continue
            # 关键字匹配
            lower_path = dirpath.lower()
            if any(kw in lower_path for kw in SKIP_PATH_KEYWORDS):
                dirnames[:] = []
                continue
            pruned = []
            for d in dirnames:
                low = d.lower()
                if low in SKIP_DIR_NAMES:
                    continue
                if low.endswith(SKIP_DIR_SUFFIXES):
                    continue
                if any(kw in low for kw in SKIP_PATH_KEYWORDS):
                    continue
                if low.startswith(".") and not include_hidden:
                    continue
                pruned.append(d)
            dirnames[:] = pruned
            for name in filenames:
                if not include_hidden and name.startswith("."):
                    continue
                full = os.path.join(dirpath, name)
                yield Path(full)


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def register_device(conn: sqlite3.Connection, device_id: str, label: str) -> None:
    now = _now_iso()
    row = conn.execute(
        "SELECT device_id FROM devices WHERE device_id = ?", (device_id,)
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE devices SET last_seen = ?, label = COALESCE(NULLIF(?,''),label) "
            "WHERE device_id = ?",
            (now, label, device_id),
        )
    else:
        conn.execute(
            "INSERT INTO devices (device_id, device_type, label, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?)",
            (device_id, "macos", label, now, now),
        )
    conn.commit()


def start_batch(conn: sqlite3.Connection, device_id: str, note: str) -> str:
    batch_id = _now_iso()
    conn.execute(
        "INSERT INTO scan_batches (batch_id, device_id, started_at, note) "
        "VALUES (?, ?, ?, ?)",
        (batch_id, device_id, batch_id, note),
    )
    conn.commit()
    return batch_id


def finish_batch(
    conn: sqlite3.Connection, batch_id: str, scanned: int, inserted: int, updated: int, errors: int
) -> None:
    conn.execute(
        "UPDATE scan_batches SET finished_at = ?, scanned = ?, inserted = ?, "
        "updated = ?, errors = ? WHERE batch_id = ?",
        (_now_iso(), scanned, inserted, updated, errors, batch_id),
    )
    conn.commit()


def upsert_file(
    conn: sqlite3.Connection, device_id: str, batch_id: str,
    path: Path, st: os.stat_result,
) -> str:
    now = _now_iso()
    ext = path.suffix.lower()
    kind = kind_of(ext)
    mtime_iso = dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
    ctime_iso = dt.datetime.fromtimestamp(st.st_ctime).isoformat(timespec="seconds")
    # macOS st_birthtime 是真·创建时间
    birth = getattr(st, "st_birthtime", None)
    if birth:
        ctime_iso = dt.datetime.fromtimestamp(birth).isoformat(timespec="seconds")
    eff = mtime_iso  # 本版不做 EXIF
    source_path = str(path)
    file_name = path.name

    row = conn.execute(
        "SELECT id FROM files WHERE device_id = ? AND source_path = ?",
        (device_id, source_path),
    ).fetchone()
    if row is None:
        conn.execute(
            """
            INSERT INTO files (
                device_id, source_path, file_name, ext, size_bytes,
                mtime, ctime, effective_time, kind,
                scan_batch, first_seen, last_seen, deleted
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (device_id, source_path, file_name, ext, st.st_size,
             mtime_iso, ctime_iso, eff, kind,
             batch_id, now, now),
        )
        return "inserted"
    else:
        conn.execute(
            """
            UPDATE files SET
                file_name = ?, ext = ?, size_bytes = ?,
                mtime = ?, ctime = ?, effective_time = ?, kind = ?,
                scan_batch = ?, last_seen = ?, deleted = 0
            WHERE id = ?
            """,
            (file_name, ext, st.st_size, mtime_iso, ctime_iso, eff, kind,
             batch_id, now, row[0]),
        )
        return "updated"


# ---- main ------------------------------------------------------------------

def default_roots() -> List[Path]:
    home = Path.home()
    return [
        home / "Pictures",
        home / "Downloads",
        home / "Desktop",
        home / "Documents",
    ]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="mini 本地自扫 (生成 archive_mini.db)")
    ap.add_argument("--root", dest="roots", action="append",
                    help="要扫的目录 (可重复)。默认: ~/Pictures ~/Downloads ~/Desktop ~/Documents")
    ap.add_argument("--db", default="./archive_mini.db", help="输出 DB 路径")
    ap.add_argument("--include-hidden", action="store_true")
    ap.add_argument("--since", help="YYYY-MM-DD (按 mtime 过滤)")
    args = ap.parse_args(argv)

    roots = [Path(r) for r in args.roots] if args.roots else default_roots()

    since_iso = None
    if args.since:
        try:
            since_iso = dt.datetime.strptime(args.since, "%Y-%m-%d").isoformat(timespec="seconds")
        except ValueError:
            print(f"[error] bad --since: {args.since}", file=sys.stderr)
            return 2

    hostname = socket.gethostname().split(".")[0] or "mini"
    device_id = "macos:{}".format(hostname)
    label = "{} {} ({})".format(
        hostname,
        platform.system(),
        platform.mac_ver()[0] if platform.mac_ver()[0] else platform.release(),
    )

    db_path = Path(args.db).expanduser().resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    print(f"[start] python={sys.version.split()[0]} device_id={device_id}")
    print(f"[start] roots={[str(r) for r in roots]}")
    print(f"[start] db={db_path}")
    print(f"[start] since={since_iso or '(all)'}")

    conn = sqlite3.connect(str(db_path))
    ensure_schema(conn)
    register_device(conn, device_id, label)
    batch_id = start_batch(conn, device_id, "scan_mini.py")

    scanned = inserted = updated = errors = 0
    started = time.time()
    last_log = started

    try:
        for p in iter_files(roots, include_hidden=args.include_hidden):
            scanned += 1
            now = time.time()
            if now - last_log > 5 or scanned % 500 == 0:
                print(f"[scan] {scanned} files, ins={inserted} upd={updated} err={errors}  {p}")
                last_log = now

            try:
                st = p.stat()
            except OSError:
                errors += 1
                continue

            if since_iso:
                mtime_iso = dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
                if mtime_iso < since_iso:
                    continue

            try:
                result = upsert_file(conn, device_id, batch_id, p, st)
                if result == "inserted":
                    inserted += 1
                else:
                    updated += 1
            except Exception as e:
                errors += 1
                if errors < 20:
                    print(f"[err] {e}: {p}", file=sys.stderr)

            if scanned % 1000 == 0:
                conn.commit()
        conn.commit()
    finally:
        elapsed = round(time.time() - started, 1)
        finish_batch(conn, batch_id, scanned, inserted, updated, errors)
        conn.close()
        print("=" * 60)
        print(f"[done] scanned={scanned} ins={inserted} upd={updated} err={errors}")
        print(f"[done] elapsed={elapsed}s  db={db_path}  size={db_path.stat().st_size // 1024} KB")
        print("=" * 60)
        print()
        print(f"下一步: 把 '{db_path}' 通过 AirDrop / U 盘 / 微信传回 Windows")
        print(f"       然后在 Win 上运行: python portable_mbp/merge_to_main.py <path to db>")

    return 0


if __name__ == "__main__":
    sys.exit(main())
