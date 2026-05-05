"""
device_archive_tool — unified multi-device file archiver.

MVP commands:
  scan    — run a scanner on one device, write results into the SQLite index
  query   — search the index by date range / device / kind / ext
  stats   — show per-device / per-kind counts
  devices — list registered devices

Phase 1 only Windows works; iOS/Android/macOS adapters are stubs.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path
from typing import Optional

# Force stdout to UTF-8 for Windows console (iphone_scan_tool lesson).
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from core.index import IndexDB
from core.scanner import ScanFilter


DEFAULT_DB = Path(__file__).resolve().parent / "data" / "archive.db"


def _parse_date(s: Optional[str]) -> Optional[dt.datetime]:
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y"):
        try:
            return dt.datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise SystemExit(f"Invalid date: {s!r} (expected YYYY-MM-DD / YYYY-MM / YYYY)")


def _load_scanner(device: str, args: argparse.Namespace):
    if device == "windows":
        from adapters.windows import WindowsScanner
        return WindowsScanner()
    if device == "ios":
        from adapters.ios import IOSScanner
        return IOSScanner(udid=args.udid)
    if device == "android":
        from adapters.android import AndroidScanner
        return AndroidScanner(serial=args.serial)
    if device == "macos":
        from adapters.macos import MacOSScanner
        if not args.host:
            raise SystemExit("--host is required for device=macos")
        return MacOSScanner(host=args.host, user=args.user, ssh_key=args.ssh_key)
    raise SystemExit(f"Unknown device: {device}")


# ---- commands -------------------------------------------------------------

def cmd_scan(args: argparse.Namespace) -> int:
    scanner = _load_scanner(args.device, args)
    if args.roots:
        if args.device == "windows":
            scanner.roots = [Path(r) for r in args.roots]
        elif args.device == "macos":
            scanner.roots = list(args.roots)
        else:
            print(
                f"[warn] --root only applies to windows/macos; ignored for {args.device}",
                file=sys.stderr,
            )

    if hasattr(scanner, "probe") and not scanner.probe():
        print(
            f"[error] device {args.device} not reachable. "
            "For ios: check iTunes/Apple Mobile Device + Trust dialog. "
            "For android: run `adb devices`. "
            "For macos: check ssh {host}.",
            file=sys.stderr,
        )
        return 2

    flt = ScanFilter(
        since=_parse_date(args.since),
        until=_parse_date(args.until),
        kinds=set(args.kind) if args.kind else None,
        exts={e.lower() if e.startswith(".") else "." + e.lower() for e in (args.ext or [])}
        or None,
        include_hidden=args.include_hidden,
        compute_hash=args.compute_hash,
        compute_phash=args.compute_phash,
        max_hash_size_mb=args.max_hash_size_mb,
    )

    db = IndexDB(Path(args.db))
    print(
        f"[scan] device={args.device} since={flt.since} until={flt.until} "
        f"kinds={flt.kinds} exts={flt.exts}",
        file=sys.stderr,
    )

    def progress(stage: str, counters: dict) -> None:
        print(
            f"[{stage}] scanned={counters['scanned']} "
            f"ins={counters['inserted']} upd={counters['updated']} "
            f"err={counters['errors']}",
            file=sys.stderr,
        )

    counters = scanner.run(db, flt, progress=progress)
    print(
        f"[done] elapsed={counters['elapsed_sec']}s  "
        f"ins={counters['inserted']} upd={counters['updated']} "
        f"err={counters['errors']}",
        file=sys.stderr,
    )
    db.close()
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    db = IndexDB(Path(args.db))
    since = _parse_date(args.since)
    until = _parse_date(args.until)
    rows = list(
        db.query(
            since=since.isoformat() if since else None,
            until=until.isoformat() if until else None,
            device_id=args.device_id,
            kind=args.kind,
            ext=args.ext,
            limit=args.limit,
        )
    )
    if not rows:
        print("(no results)")
        db.close()
        return 0
    for r in rows:
        t = r["effective_time"] or ""
        print(
            f"{t[:19]:<19}  {r['kind']:<5}  {r['device_id']:<30}  {r['source_path']}"
        )
    print(f"\n{len(rows)} row(s)", file=sys.stderr)
    db.close()
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    db = IndexDB(Path(args.db))
    s = db.stats()
    print(f"total files: {s['total_files']}")
    print("per device :")
    for k, v in sorted(s["per_device"].items()):
        print(f"  {v:>8}  {k}")
    print("per kind   :")
    for k, v in sorted(s["per_kind"].items()):
        print(f"  {v:>8}  {k}")
    db.close()
    return 0


def cmd_rehash(args: argparse.Namespace) -> int:
    from core.hashing import phash_of_image, sha256_of_file

    db = IndexDB(Path(args.db))
    size_cap = args.max_size_mb * 1024 * 1024
    done = failed = skipped = 0
    kinds = args.kind or None
    rows = list(
        db.iter_missing_hash(
            kinds=kinds, want_phash=args.phash, limit=args.limit
        )
    )
    total = len(rows)
    if total == 0:
        print("(nothing to rehash)")
        db.close()
        return 0
    print(
        f"[rehash] {total} files, mode={'phash' if args.phash else 'sha256'}",
        file=sys.stderr,
    )
    for i, r in enumerate(rows, 1):
        p = Path(r["source_path"])
        if not p.exists():
            skipped += 1
            continue
        if args.phash:
            ph = phash_of_image(p)
            if ph is None:
                failed += 1
            else:
                db.update_hash(r["id"], phash=ph)
                done += 1
        else:
            if size_cap and (r["size_bytes"] or 0) > size_cap:
                skipped += 1
                continue
            sha = sha256_of_file(p)
            if sha is None:
                failed += 1
            else:
                db.update_hash(r["id"], sha256=sha)
                done += 1
        if i % 50 == 0:
            db.commit()
            print(
                f"[rehash] {i}/{total} done={done} failed={failed} skipped={skipped}",
                file=sys.stderr,
            )
    db.commit()
    print(
        f"[done] processed={total} done={done} failed={failed} skipped={skipped}",
        file=sys.stderr,
    )
    db.close()
    return 0


def _fmt_bytes(n: Optional[int]) -> str:
    if not n:
        return "0B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}PB"


def _near_dup_groups(
    db: IndexDB, threshold: int
) -> list[dict]:
    """Union-Find on phashes with Hamming distance <= threshold."""
    from core.hashing import hamming

    all_items = list(db.iter_phashes())  # (id, phash, size)

    def _entropy_ok(h: str) -> bool:
        try:
            v = int(h, 16)
        except ValueError:
            return False
        bits = bin(v).count("1")
        return 8 <= bits <= 56
    items_ent = [x for x in all_items if _entropy_ok(x[1])]
    dropped_entropy = len(all_items) - len(items_ent)

    # Near-dup is only meaningful for "photos worth archiving". Drop tiny
    # build-artifact icons — they swarm the output otherwise.
    def _size_ok(size: int) -> bool:
        return size >= 50 * 1024  # 50 KB
    items = [x for x in items_ent if _size_ok(x[2])]
    dropped_size = len(items_ent) - len(items)

    if dropped_entropy or dropped_size:
        print(
            f"[info] dropped {dropped_entropy} low-entropy, "
            f"{dropped_size} tiny (<50KB) phashes from near-dup pool",
            file=sys.stderr,
        )
    n = len(items)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    # O(n^2) pairwise. Fine up to ~20k rows; bail with a warning past that.
    if n > 20000:
        print(
            f"[warn] {n} phash rows — O(n^2) will be slow. Consider narrowing by kind/ext first.",
            file=sys.stderr,
        )
    for i in range(n):
        for j in range(i + 1, n):
            if hamming(items[i][1], items[j][1]) <= threshold:
                union(i, j)

    clusters: dict[int, list[int]] = {}
    for i in range(n):
        clusters.setdefault(find(i), []).append(i)

    out = []
    for members in clusters.values():
        if len(members) < 2:
            continue
        ids = [items[m][0] for m in members]
        total_bytes = sum(items[m][2] for m in members)
        out.append({
            "phash": items[members[0]][1],
            "count": len(members),
            "total_bytes": total_bytes,
            "ids": ids,
        })
    out.sort(key=lambda g: -g["total_bytes"])
    return out


def cmd_dupes(args: argparse.Namespace) -> int:
    db = IndexDB(Path(args.db))
    if args.near:
        groups = _near_dup_groups(db, threshold=args.threshold)
        label = f"near-dup (Hamming<={args.threshold})"
    else:
        groups = db.find_exact_dupes(min_size=args.min_size_mb * 1024 * 1024)
        label = "exact"
    if not groups:
        print("(no exact duplicates; did you run scan with --compute-hash or rehash?)")
        db.close()
        return 0
    total_wasted = 0
    for g in groups:
        # wasted bytes = (n-1) * avg size
        wasted = g["total_bytes"] - (g["total_bytes"] // g["count"])
        total_wasted += wasted
    print(
        f"[dupes:{label}] {len(groups)} group(s), "
        f"~{_fmt_bytes(total_wasted)} reclaimable"
    )
    for g in groups[: args.show]:
        rows = db.files_by_ids(g["ids"])
        key = g.get("sha256") or g.get("phash") or ""
        sizes = ", ".join(_fmt_bytes(r["size_bytes"]) for r in rows[:3])
        print(
            f"\n-- key={key[:16]}...  count={g['count']}  sizes=[{sizes}]"
        )
        for r in rows:
            t = (r["effective_time"] or "")[:19]
            print(f"   [{t:<19}] {r['device_id']:<25} {r['source_path']}")
    db.close()
    return 0


def cmd_devices(args: argparse.Namespace) -> int:
    db = IndexDB(Path(args.db))
    cur = db._conn.execute(
        "SELECT device_id, device_type, label, first_seen, last_seen FROM devices "
        "ORDER BY last_seen DESC"
    )
    for row in cur:
        print("  ".join(str(x) for x in row))
    db.close()
    return 0


# ---- arg parser -----------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="device-archive")
    ap.add_argument(
        "--db", default=str(DEFAULT_DB),
        help=f"SQLite index path (default: {DEFAULT_DB})",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("scan", help="scan a device into the index")
    sp.add_argument("--device", required=True,
                    choices=["windows", "ios", "android", "macos"])
    sp.add_argument("--root", dest="roots", action="append",
                    help="root path (windows only, repeatable)")
    sp.add_argument("--since", help="YYYY-MM-DD / YYYY-MM / YYYY")
    sp.add_argument("--until", help="YYYY-MM-DD / YYYY-MM / YYYY")
    sp.add_argument("--kind", action="append",
                    choices=["image", "video", "doc", "audio", "other"],
                    help="filter by kind (repeatable)")
    sp.add_argument("--ext", action="append",
                    help="filter by extension, e.g. .jpg .heic (repeatable)")
    sp.add_argument("--include-hidden", action="store_true")
    # device-specific selectors
    sp.add_argument("--udid", help="iOS device UDID (ios only)")
    sp.add_argument("--serial", help="Android device serial (android only)")
    sp.add_argument("--host", help="remote host for macos")
    sp.add_argument("--user", help="ssh user for macos")
    sp.add_argument("--ssh-key", help="ssh private key path (macos)")
    sp.add_argument("--compute-hash", action="store_true",
                    help="compute SHA256 for each file (slow, enables dedup)")
    sp.add_argument("--compute-phash", action="store_true",
                    help="compute perceptual hash for images (near-dup detection)")
    sp.add_argument("--max-hash-size-mb", type=int, default=0,
                    help="skip SHA256 for files above this size in MB (0=no cap)")
    sp.set_defaults(func=cmd_scan)

    sp = sub.add_parser("query", help="search the index")
    sp.add_argument("--since")
    sp.add_argument("--until")
    sp.add_argument("--device-id")
    sp.add_argument("--kind")
    sp.add_argument("--ext")
    sp.add_argument("--limit", type=int, default=200)
    sp.set_defaults(func=cmd_query)

    sp = sub.add_parser("stats", help="show index stats")
    sp.set_defaults(func=cmd_stats)

    sp = sub.add_parser("devices", help="list registered devices")
    sp.set_defaults(func=cmd_devices)

    sp = sub.add_parser("rehash", help="compute SHA256/pHash for indexed files that don't have it yet")
    sp.add_argument("--kind", action="append",
                    choices=["image", "video", "doc", "audio", "other"])
    sp.add_argument("--phash", action="store_true",
                    help="fill perceptual hash instead of SHA256")
    sp.add_argument("--max-size-mb", type=int, default=0,
                    help="skip files above this size in MB (0=no cap)")
    sp.add_argument("--limit", type=int, default=0,
                    help="max rows to process (0=all)")
    sp.set_defaults(func=cmd_rehash)

    sp = sub.add_parser("dupes", help="find duplicate files by SHA256 (default) or pHash (--near)")
    sp.add_argument("--min-size-mb", type=int, default=0,
                    help="ignore groups where files are smaller than this (exact mode)")
    sp.add_argument("--show", type=int, default=20,
                    help="show top N groups (by total bytes)")
    sp.add_argument("--near", action="store_true",
                    help="use perceptual-hash Hamming distance instead of SHA256")
    sp.add_argument("--threshold", type=int, default=8,
                    help="max Hamming distance for near-dup (default 8)")
    sp.set_defaults(func=cmd_dupes)

    return ap


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
