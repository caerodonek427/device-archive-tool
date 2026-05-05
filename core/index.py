"""
Unified SQLite index for device_archive_tool.

One DB file, one main table `files` holding every scanned record across
devices. Schema is intentionally flat — makes cross-device queries trivial.

Time fields are stored as ISO-8601 strings (SQLite has no native datetime
but lexicographic order matches chronological order for ISO-8601).
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator, Optional


SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    device_id    TEXT PRIMARY KEY,
    device_type  TEXT NOT NULL,           -- windows | ios | android | macos
    label        TEXT,                    -- user-friendly name
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id     TEXT NOT NULL,
    source_path   TEXT NOT NULL,          -- path on the origin device
    file_name     TEXT NOT NULL,
    ext           TEXT,                   -- lowercase, with leading dot
    size_bytes    INTEGER,
    sha256        TEXT,                   -- full-content hash (nullable = not computed yet)
    phash         TEXT,                   -- perceptual hash for images (nullable)
    exif_time     TEXT,                   -- capture time from EXIF/video metadata
    mtime         TEXT,                   -- filesystem modified time
    ctime         TEXT,                   -- filesystem created time
    effective_time TEXT,                  -- best-guess timestamp = exif_time or mtime
    make          TEXT,
    model         TEXT,
    kind          TEXT,                   -- image | video | doc | audio | other
    scan_batch    TEXT NOT NULL,          -- ISO timestamp of the scan that inserted this row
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
    batch_id     TEXT PRIMARY KEY,        -- ISO timestamp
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


@dataclass
class FileRecord:
    device_id: str
    source_path: str
    file_name: str
    ext: Optional[str] = None
    size_bytes: Optional[int] = None
    sha256: Optional[str] = None
    phash: Optional[str] = None
    exif_time: Optional[str] = None
    mtime: Optional[str] = None
    ctime: Optional[str] = None
    effective_time: Optional[str] = None
    make: Optional[str] = None
    model: Optional[str] = None
    kind: Optional[str] = None


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class IndexDB:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    # ---- device registration ---------------------------------------------

    def register_device(self, device_id: str, device_type: str, label: str = "") -> None:
        now = _now_iso()
        cur = self._conn.execute(
            "SELECT device_id FROM devices WHERE device_id = ?", (device_id,)
        )
        if cur.fetchone():
            self._conn.execute(
                "UPDATE devices SET last_seen = ?, label = COALESCE(NULLIF(?, ''), label) "
                "WHERE device_id = ?",
                (now, label, device_id),
            )
        else:
            self._conn.execute(
                "INSERT INTO devices (device_id, device_type, label, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?, ?)",
                (device_id, device_type, label, now, now),
            )
        self._conn.commit()

    # ---- batch tracking --------------------------------------------------

    def start_batch(self, device_id: str, note: str = "") -> str:
        batch_id = _now_iso()
        self._conn.execute(
            "INSERT INTO scan_batches (batch_id, device_id, started_at, note) "
            "VALUES (?, ?, ?, ?)",
            (batch_id, device_id, batch_id, note),
        )
        self._conn.commit()
        return batch_id

    def finish_batch(
        self, batch_id: str, scanned: int, inserted: int, updated: int, errors: int
    ) -> None:
        self._conn.execute(
            "UPDATE scan_batches SET finished_at = ?, scanned = ?, "
            "inserted = ?, updated = ?, errors = ? WHERE batch_id = ?",
            (_now_iso(), scanned, inserted, updated, errors, batch_id),
        )
        self._conn.commit()

    # ---- file upsert -----------------------------------------------------

    def upsert_file(self, rec: FileRecord, batch_id: str) -> str:
        """Insert or refresh a single file record. Returns 'inserted' or 'updated'."""
        now = _now_iso()
        data = asdict(rec)
        cur = self._conn.execute(
            "SELECT id FROM files WHERE device_id = ? AND source_path = ?",
            (rec.device_id, rec.source_path),
        )
        row = cur.fetchone()
        if row is None:
            cols = list(data.keys()) + ["scan_batch", "first_seen", "last_seen", "deleted"]
            placeholders = ", ".join("?" for _ in cols)
            values = list(data.values()) + [batch_id, now, now, 0]
            self._conn.execute(
                f"INSERT INTO files ({', '.join(cols)}) VALUES ({placeholders})",
                values,
            )
            return "inserted"
        else:
            set_clause = ", ".join(f"{k} = ?" for k in data.keys())
            values = list(data.values()) + [batch_id, now, row[0]]
            self._conn.execute(
                f"UPDATE files SET {set_clause}, scan_batch = ?, last_seen = ?, deleted = 0 "
                "WHERE id = ?",
                values,
            )
            return "updated"

    def bulk_upsert(
        self, records: Iterable[FileRecord], batch_id: str
    ) -> tuple[int, int]:
        inserted = updated = 0
        for rec in records:
            result = self.upsert_file(rec, batch_id)
            if result == "inserted":
                inserted += 1
            else:
                updated += 1
        self._conn.commit()
        return inserted, updated

    # ---- query -----------------------------------------------------------

    def query(
        self,
        since: Optional[str] = None,
        until: Optional[str] = None,
        device_id: Optional[str] = None,
        kind: Optional[str] = None,
        ext: Optional[str] = None,
        limit: int = 1000,
    ) -> Iterator[dict]:
        where = ["deleted = 0"]
        params: list = []
        if since:
            where.append("effective_time >= ?")
            params.append(since)
        if until:
            where.append("effective_time <= ?")
            params.append(until)
        if device_id:
            where.append("device_id = ?")
            params.append(device_id)
        if kind:
            where.append("kind = ?")
            params.append(kind)
        if ext:
            where.append("ext = ?")
            params.append(ext.lower())
        sql = (
            "SELECT * FROM files WHERE "
            + " AND ".join(where)
            + " ORDER BY effective_time DESC LIMIT ?"
        )
        params.append(limit)
        cur = self._conn.execute(sql, params)
        cols = [d[0] for d in cur.description]
        for row in cur:
            yield dict(zip(cols, row))

    # ---- hash maintenance ------------------------------------------------

    def iter_missing_hash(
        self,
        kinds: Optional[Iterable[str]] = None,
        want_phash: bool = False,
        limit: int = 0,
    ) -> Iterator[dict]:
        """Yield rows that still need sha256 (or phash when want_phash=True)."""
        where = ["deleted = 0"]
        params: list = []
        if want_phash:
            where.append("phash IS NULL")
            where.append("kind = 'image'")
        else:
            where.append("sha256 IS NULL")
        if kinds:
            placeholders = ",".join("?" for _ in kinds)
            where.append(f"kind IN ({placeholders})")
            params.extend(kinds)
        sql = f"SELECT id, source_path, kind, size_bytes FROM files WHERE {' AND '.join(where)}"
        if limit:
            sql += f" LIMIT {int(limit)}"
        cur = self._conn.execute(sql, params)
        cols = [d[0] for d in cur.description]
        for row in cur:
            yield dict(zip(cols, row))

    def update_hash(
        self, file_id: int, sha256: Optional[str] = None, phash: Optional[str] = None
    ) -> None:
        sets = []
        params: list = []
        if sha256 is not None:
            sets.append("sha256 = ?")
            params.append(sha256)
        if phash is not None:
            sets.append("phash = ?")
            params.append(phash)
        if not sets:
            return
        params.append(file_id)
        self._conn.execute(
            f"UPDATE files SET {', '.join(sets)} WHERE id = ?", params
        )

    def commit(self) -> None:
        self._conn.commit()

    # ---- dupes -----------------------------------------------------------

    def find_exact_dupes(self, min_size: int = 0) -> list[dict]:
        """Group files with identical sha256 (size_bytes agrees by definition)."""
        cur = self._conn.execute(
            """
            SELECT sha256, COUNT(*) AS n, SUM(size_bytes) AS total_bytes,
                   GROUP_CONCAT(id) AS ids
            FROM files
            WHERE deleted = 0 AND sha256 IS NOT NULL AND size_bytes >= ?
            GROUP BY sha256
            HAVING n > 1
            ORDER BY total_bytes DESC
            """,
            (min_size,),
        )
        groups = []
        for sha, n, total, ids in cur:
            groups.append({"sha256": sha, "count": n, "total_bytes": total,
                           "ids": [int(x) for x in ids.split(",")]})
        return groups

    def iter_phashes(self) -> Iterator[tuple[int, str, int]]:
        """Yield (id, phash, size_bytes) for every file with a phash."""
        cur = self._conn.execute(
            "SELECT id, phash, COALESCE(size_bytes, 0) FROM files "
            "WHERE deleted = 0 AND phash IS NOT NULL"
        )
        for row in cur:
            yield int(row[0]), str(row[1]), int(row[2])

    def files_by_ids(self, ids: list[int]) -> list[dict]:
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        cur = self._conn.execute(
            f"SELECT * FROM files WHERE id IN ({placeholders})", ids
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur]

    def stats(self) -> dict:
        out: dict = {}
        cur = self._conn.execute("SELECT COUNT(*) FROM files WHERE deleted = 0")
        out["total_files"] = cur.fetchone()[0]
        cur = self._conn.execute(
            "SELECT device_id, COUNT(*) FROM files WHERE deleted = 0 GROUP BY device_id"
        )
        out["per_device"] = dict(cur.fetchall())
        cur = self._conn.execute(
            "SELECT kind, COUNT(*) FROM files WHERE deleted = 0 GROUP BY kind"
        )
        out["per_kind"] = dict(cur.fetchall())
        return out

    def close(self) -> None:
        self._conn.close()


@contextmanager
def open_index(db_path: Path):
    db = IndexDB(db_path)
    try:
        yield db
    finally:
        db.close()
