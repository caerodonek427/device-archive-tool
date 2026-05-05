#!/usr/bin/env python3
"""
scan_remote_mini.py — 在 MBP 上 ssh 扫 mini.

原理: ssh ownstaff@10.243.90.221 "find ... | xargs stat -f '%z|%m|%N'"
大量文件时比每文件一次 ssh 快 1000 倍。

用法:
    python3 scan_remote_mini.py
    python3 scan_remote_mini.py --host 10.243.90.221 --user ownstaff
    python3 scan_remote_mini.py --root '~/Pictures' --root '~/Movies'

Python 3.8+ 兼容,只用标准库。
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional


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

DEFAULT_ROOTS = ["~/Pictures", "~/Downloads", "~/Desktop", "~/Documents"]


def _now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def kind_of(ext: str) -> str:
    return EXT_KIND.get(ext.lower(), "other")


def _quote(s: str) -> str:
    """Escape spaces for remote shell (we want ~ to be expanded)."""
    return s.replace(" ", "\\ ")


def ssh_exec(host: str, user: Optional[str], remote_cmd: str,
             ssh_key: Optional[str] = None, timeout: int = 1800):
    ssh = shutil.which("ssh") or "ssh"
    args = [ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    if ssh_key:
        args += ["-i", ssh_key]
    target = f"{user}@{host}" if user else host
    args += [target, remote_cmd]
    try:
        p = subprocess.run(args, capture_output=True, text=True,
                           timeout=timeout, encoding="utf-8", errors="replace")
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def register_device(conn, device_id, label):
    now = _now_iso()
    row = conn.execute(
        "SELECT device_id FROM devices WHERE device_id = ?", (device_id,)
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE devices SET last_seen = ?, label = COALESCE(NULLIF(?,''),label) WHERE device_id = ?",
            (now, label, device_id),
        )
    else:
        conn.execute(
            "INSERT INTO devices (device_id, device_type, label, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?)",
            (device_id, "macos", label, now, now),
        )
    conn.commit()


def start_batch(conn, device_id, note):
    batch_id = _now_iso()
    conn.execute(
        "INSERT INTO scan_batches (batch_id, device_id, started_at, note) VALUES (?,?,?,?)",
        (batch_id, device_id, batch_id, note),
    )
    conn.commit()
    return batch_id


def finish_batch(conn, batch_id, scanned, inserted, updated, errors):
    conn.execute(
        "UPDATE scan_batches SET finished_at=?, scanned=?, inserted=?, updated=?, errors=? "
        "WHERE batch_id=?",
        (_now_iso(), scanned, inserted, updated, errors, batch_id),
    )
    conn.commit()


def main(argv=None):
    ap = argparse.ArgumentParser(description="在 MBP 上远程扫 mini")
    ap.add_argument("--host", default="10.243.90.221",
                    help="mini 的 ZeroTier IP (默认 10.243.90.221)")
    ap.add_argument("--user", default="ownstaff", help="SSH 用户")
    ap.add_argument("--ssh-key", default=None, help="SSH 私钥路径")
    ap.add_argument("--root", dest="roots", action="append",
                    help=f"远程目录 (可重复,默认 {DEFAULT_ROOTS})")
    ap.add_argument("--db", default="./archive_mini_remote.db",
                    help="输出 DB 路径")
    ap.add_argument("--since", help="YYYY-MM-DD (按 mtime 过滤)")
    args = ap.parse_args(argv)

    roots = args.roots or list(DEFAULT_ROOTS)
    since_iso = None
    if args.since:
        try:
            since_iso = dt.datetime.strptime(args.since, "%Y-%m-%d").isoformat(timespec="seconds")
        except ValueError:
            print(f"[error] bad --since: {args.since}", file=sys.stderr)
            return 2

    # 1. probe
    print(f"[probe] ssh {args.user}@{args.host}")
    rc, out, err = ssh_exec(args.host, args.user, "uname -s && sw_vers -productVersion 2>/dev/null || true",
                            ssh_key=args.ssh_key, timeout=15)
    if rc != 0:
        print(f"[error] ssh probe failed: rc={rc} err={err.strip()}", file=sys.stderr)
        print(f"[hint] 确认 ssh {args.user}@{args.host} 能通, 且已 ssh-copy-id", file=sys.stderr)
        return 3
    print(f"[probe] {out.strip()}")

    # 2. get hostname for device_id
    rc, hn, _ = ssh_exec(args.host, args.user, "hostname -s", ssh_key=args.ssh_key, timeout=10)
    mini_hostname = hn.strip() if rc == 0 and hn.strip() else args.host
    device_id = f"macos:{mini_hostname}"
    label = f"{mini_hostname} remote via ssh"
    print(f"[probe] device_id={device_id}")

    # 3. find + stat in one shot, 带黑名单避免扫 .app / .photoslibrary / Parallels 等
    roots_expr = " ".join(_quote(r) for r in roots)
    # find 表达式: prune 黑名单目录后 print0
    # -name 按目录名后缀匹配 (.app / .photoslibrary 等)
    # -iname 不区分大小写
    prune_expr = (
        r"\( "
        r"-iname '*.app' -o "
        r"-iname '*.photoslibrary' -o "
        r"-iname '*.migratedphotolibrary' -o "
        r"-iname '*.photolibrary' -o "
        r"-iname '*.framework' -o "
        r"-iname '*.bundle' -o "
        r"-iname '*.xcodeproj' -o "
        r"-iname '*.xcworkspace' -o "
        r"-iname '*.pvm' -o "
        r"-iname 'Library' -o "
        r"-iname 'Parallels' -o "
        r"-iname 'node_modules' -o "
        r"-iname '.git' -o "
        r"-iname 'DerivedData' -o "
        r"-iname 'Pods' -o "
        r"-iname '.venv' -o "
        r"-iname 'venv' -o "
        r"-iname '__pycache__' -o "
        r"-iname '*honorbrowser*' -o "
        r"-iname 'chromium_*' "
        r"\) -prune"
    )
    remote_cmd = (
        f"find {roots_expr} "
        f"{prune_expr} -o -type f -print0 2>/dev/null | "
        f"xargs -0 -n 100 stat -f '%z|%m|%B|%N' 2>/dev/null"
    )
    # macOS BSD stat: %z=size %m=mtime_epoch %B=birthtime_epoch %N=name

    print(f"[scan] roots={roots}")
    print(f"[scan] running find+stat on remote (may take minutes)...")
    t0 = time.time()
    rc, out, err = ssh_exec(args.host, args.user, remote_cmd,
                            ssh_key=args.ssh_key, timeout=1800)
    if rc != 0 and not out:
        print(f"[error] remote find failed: rc={rc} err={err[:200]}", file=sys.stderr)
        return 4
    print(f"[scan] remote find done in {time.time()-t0:.1f}s, parsing {len(out.splitlines())} lines")

    # 4. parse + insert
    return _parse_and_insert(out, args.db, device_id, label, since_iso, t0)


def _parse_and_insert(out: str, db_path_str: str, device_id: str,
                       label: str, since_iso: Optional[str], t0: float):
    """Parse stat output and insert into SQLite. Extracted for testability."""
    db_path = Path(db_path_str).expanduser().resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    ensure_schema(conn)
    register_device(conn, device_id, label)
    batch_id = start_batch(conn, device_id, f"remote scan from {socket.gethostname()}")
    import os as _os

    now = _now_iso()
    scanned = inserted = updated = errors = 0
    for line in out.splitlines():
        parts = line.split("|", 3)
        if len(parts) != 4:
            continue
        try:
            size = int(parts[0])
            mtime_ep = float(parts[1])
            birth_ep = float(parts[2]) if parts[2] and parts[2] != "-" else mtime_ep
        except ValueError:
            continue
        path = parts[3].rstrip("\r\n")
        scanned += 1

        name = os.path.basename(path)
        ext = os.path.splitext(name)[1].lower()
        kind = kind_of(ext)
        try:
            mtime_iso = dt.datetime.fromtimestamp(mtime_ep).isoformat(timespec="seconds")
            ctime_iso = dt.datetime.fromtimestamp(birth_ep).isoformat(timespec="seconds")
        except (OSError, ValueError):
            errors += 1
            continue

        if since_iso and mtime_iso < since_iso:
            continue

        existing = conn.execute(
            "SELECT id FROM files WHERE device_id = ? AND source_path = ?",
            (device_id, path),
        ).fetchone()

        try:
            if existing:
                conn.execute(
                    """UPDATE files SET file_name=?, ext=?, size_bytes=?,
                       mtime=?, ctime=?, effective_time=?, kind=?,
                       scan_batch=?, last_seen=?, deleted=0 WHERE id=?""",
                    (name, ext, size, mtime_iso, ctime_iso, mtime_iso, kind,
                     batch_id, now, existing[0]),
                )
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO files (device_id, source_path, file_name, ext, size_bytes,
                       mtime, ctime, effective_time, kind,
                       scan_batch, first_seen, last_seen, deleted)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)""",
                    (device_id, path, name, ext, size,
                     mtime_iso, ctime_iso, mtime_iso, kind,
                     batch_id, now, now),
                )
                inserted += 1
        except Exception as e:
            errors += 1
            if errors < 10:
                print(f"[err] {e}: {path}", file=sys.stderr)

        if scanned % 2000 == 0:
            conn.commit()
            print(f"[progress] {scanned} rows, ins={inserted} upd={updated} err={errors}")

    conn.commit()
    elapsed = time.time() - t0
    finish_batch(conn, batch_id, scanned, inserted, updated, errors)
    conn.close()

    print("=" * 60)
    print(f"[done] scanned={scanned} ins={inserted} upd={updated} err={errors}")
    print(f"[done] elapsed={elapsed:.1f}s  db={db_path}  size={db_path.stat().st_size // 1024} KB")
    print("=" * 60)
    print()
    print(f"下一步: 把 '{db_path}' 传回 Windows")
    print(f"       然后 Win 上运行: python portable_mbp/merge_to_main.py <path-to-db>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
