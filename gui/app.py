"""
device_archive_tool GUI — Streamlit timeline browser.

Layout:
  [sidebar]                                 [main]
    device multiselect                       month heatmap (bar chart: files/month)
    kind multiselect                         > expand a month to see days
    date range                               > expand a day to see thumbs
    min-size slider                          dupes tab
    search path substring                    stats tab
    refresh button

Port: 8768 (8765=math_exam, 8766=stock_quant, 8768=device_archive).
"""
from __future__ import annotations

import base64
import io
import sqlite3
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import pandas as pd
import streamlit as st

try:
    from PIL import Image
    _HAS_PIL = True
except Exception:
    _HAS_PIL = False


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = REPO_ROOT / "data" / "archive.db"


st.set_page_config(
    page_title="device_archive_tool",
    page_icon="📇",
    layout="wide",
    initial_sidebar_state="expanded",
)


# ---- data access (cached) --------------------------------------------------

@st.cache_resource
def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@st.cache_data(ttl=60)
def load_devices(db_path: str) -> list[dict]:
    conn = _connect(db_path)
    rows = conn.execute(
        "SELECT device_id, device_type, label, first_seen, last_seen FROM devices"
    ).fetchall()
    return [dict(r) for r in rows]


@st.cache_data(ttl=60)
def month_counts(
    db_path: str,
    devices: tuple[str, ...],
    kinds: tuple[str, ...],
    min_size: int,
    path_like: str,
    since: Optional[str],
    until: Optional[str],
) -> pd.DataFrame:
    conn = _connect(db_path)
    where = ["deleted = 0"]
    params: list = []
    if devices:
        where.append("device_id IN (" + ",".join("?" * len(devices)) + ")")
        params.extend(devices)
    if kinds:
        where.append("kind IN (" + ",".join("?" * len(kinds)) + ")")
        params.extend(kinds)
    if min_size:
        where.append("COALESCE(size_bytes,0) >= ?")
        params.append(min_size)
    if path_like:
        where.append("source_path LIKE ?")
        params.append(f"%{path_like}%")
    if since:
        where.append("effective_time >= ?")
        params.append(since)
    if until:
        where.append("effective_time <= ?")
        params.append(until)
    sql = (
        "SELECT substr(effective_time,1,7) AS ym, "
        "COUNT(*) AS n, SUM(COALESCE(size_bytes,0)) AS bytes "
        f"FROM files WHERE {' AND '.join(where)} "
        "GROUP BY ym ORDER BY ym"
    )
    rows = conn.execute(sql, params).fetchall()
    df = pd.DataFrame([dict(r) for r in rows])
    if df.empty:
        return df
    df = df[df["ym"].notna() & (df["ym"] != "")]
    return df


@st.cache_data(ttl=60)
def day_counts(db_path: str, ym: str, filters_key: tuple) -> pd.DataFrame:
    # filters_key = (devices, kinds, min_size, path_like) — passed to invalidate cache
    devices, kinds, min_size, path_like = filters_key
    conn = _connect(db_path)
    where = ["deleted = 0", "substr(effective_time,1,7) = ?"]
    params: list = [ym]
    if devices:
        where.append("device_id IN (" + ",".join("?" * len(devices)) + ")")
        params.extend(devices)
    if kinds:
        where.append("kind IN (" + ",".join("?" * len(kinds)) + ")")
        params.extend(kinds)
    if min_size:
        where.append("COALESCE(size_bytes,0) >= ?")
        params.append(min_size)
    if path_like:
        where.append("source_path LIKE ?")
        params.append(f"%{path_like}%")
    sql = (
        "SELECT substr(effective_time,1,10) AS d, COUNT(*) AS n, "
        "SUM(COALESCE(size_bytes,0)) AS bytes "
        f"FROM files WHERE {' AND '.join(where)} "
        "GROUP BY d ORDER BY d"
    )
    rows = conn.execute(sql, params).fetchall()
    return pd.DataFrame([dict(r) for r in rows])


@st.cache_data(ttl=60)
def files_on_day(db_path: str, d: str, filters_key: tuple, limit: int = 200) -> list[dict]:
    devices, kinds, min_size, path_like = filters_key
    conn = _connect(db_path)
    where = ["deleted = 0", "substr(effective_time,1,10) = ?"]
    params: list = [d]
    if devices:
        where.append("device_id IN (" + ",".join("?" * len(devices)) + ")")
        params.extend(devices)
    if kinds:
        where.append("kind IN (" + ",".join("?" * len(kinds)) + ")")
        params.extend(kinds)
    if min_size:
        where.append("COALESCE(size_bytes,0) >= ?")
        params.append(min_size)
    if path_like:
        where.append("source_path LIKE ?")
        params.append(f"%{path_like}%")
    sql = (
        "SELECT id, device_id, source_path, file_name, ext, size_bytes, kind, "
        "effective_time, exif_time, mtime, sha256 "
        f"FROM files WHERE {' AND '.join(where)} "
        "ORDER BY effective_time LIMIT ?"
    )
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


@st.cache_data(ttl=60)
def exact_dupes(db_path: str, min_size: int) -> list[dict]:
    conn = _connect(db_path)
    groups = conn.execute(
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
    ).fetchall()
    out = []
    for g in groups:
        out.append({
            "sha256": g["sha256"],
            "n": g["n"],
            "total_bytes": g["total_bytes"],
            "ids": [int(x) for x in g["ids"].split(",")],
        })
    return out


def files_by_ids(db_path: str, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    conn = _connect(db_path)
    rows = conn.execute(
        f"SELECT * FROM files WHERE id IN ({','.join('?'*len(ids))})", ids
    ).fetchall()
    return [dict(r) for r in rows]


# ---- thumbnails (lazy + cached via Streamlit) -----------------------------

@st.cache_data(ttl=600, max_entries=500)
def thumb_data_uri(path: str, size: int = 160) -> Optional[str]:
    """Return a data:image/jpeg;base64,... URI, or None if unavailable."""
    if not _HAS_PIL:
        return None
    p = Path(path)
    if not p.exists():
        return None
    try:
        with Image.open(p) as im:
            im.thumbnail((size, size))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=75)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            return f"data:image/jpeg;base64,{b64}"
    except Exception:
        return None


# ---- helpers ---------------------------------------------------------------

def fmt_bytes(n: Optional[int]) -> str:
    if not n:
        return "0B"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}PB"


# ---- UI --------------------------------------------------------------------

def sidebar(db_path_default: str) -> dict:
    st.sidebar.title("📇 device_archive")
    db_path = st.sidebar.text_input("Index DB", value=db_path_default)
    if not Path(db_path).exists():
        st.sidebar.error("DB not found")
        st.stop()

    devs = load_devices(db_path)
    dev_options = [d["device_id"] for d in devs]
    devices = st.sidebar.multiselect(
        "Devices", dev_options, default=dev_options,
        format_func=lambda x: next(
            (f"{d['device_id']}  ({d['label'] or d['device_type']})"
             for d in devs if d["device_id"] == x), x
        ),
    )
    kinds = st.sidebar.multiselect(
        "Kinds", ["image", "video", "doc", "audio", "other"],
        default=["image", "video"],
    )
    min_size_mb = st.sidebar.slider(
        "Min size (MB)", 0.0, 100.0, 0.0, step=0.5,
    )
    path_like = st.sidebar.text_input("Path contains", value="")

    col1, col2 = st.sidebar.columns(2)
    with col1:
        since = st.date_input("Since", value=None)
    with col2:
        until = st.date_input("Until", value=None)

    if st.sidebar.button("🔄 Reload"):
        st.cache_data.clear()
        st.rerun()

    return {
        "db_path": db_path,
        "devices": tuple(devices),
        "kinds": tuple(kinds),
        "min_size": int(min_size_mb * 1024 * 1024),
        "path_like": path_like,
        "since": since.isoformat() if since else None,
        "until": (until.isoformat() + "T23:59:59") if until else None,
    }


def tab_timeline(f: dict) -> None:
    filters_key = (f["devices"], f["kinds"], f["min_size"], f["path_like"])
    df = month_counts(
        f["db_path"], f["devices"], f["kinds"],
        f["min_size"], f["path_like"], f["since"], f["until"],
    )
    if df.empty:
        st.info("No files match current filters.")
        return
    top = st.columns(3)
    top[0].metric("Months", len(df))
    top[1].metric("Files", int(df["n"].sum()))
    top[2].metric("Size", fmt_bytes(int(df["bytes"].sum())))

    st.bar_chart(df.set_index("ym")["n"], height=220)

    st.subheader("Per-month detail")
    for _, row in df.iloc[::-1].iterrows():  # latest first
        ym = row["ym"]
        label = f"📅 {ym} — {row['n']} files, {fmt_bytes(int(row['bytes']))}"
        with st.expander(label):
            days = day_counts(f["db_path"], ym, filters_key)
            if days.empty:
                st.write("(empty)")
                continue
            st.bar_chart(days.set_index("d")["n"], height=140)
            day_choice = st.selectbox(
                f"Open day (from {ym})",
                ["— pick —"] + days["d"].tolist(),
                key=f"day_{ym}",
            )
            if day_choice != "— pick —":
                _render_day(f, day_choice, filters_key)


def _render_day(f: dict, day: str, filters_key: tuple) -> None:
    files = files_on_day(f["db_path"], day, filters_key)
    if not files:
        return
    st.caption(f"{len(files)} file(s) on {day}")
    # Group by kind for a quick overview
    by_kind = defaultdict(list)
    for r in files:
        by_kind[r["kind"] or "other"].append(r)
    for kind, rows in by_kind.items():
        st.markdown(f"**{kind}** · {len(rows)}")
        # Show image thumbnails in a grid; otherwise list paths
        if kind == "image":
            cols = st.columns(6)
            for i, r in enumerate(rows[:60]):
                data = thumb_data_uri(r["source_path"])
                with cols[i % 6]:
                    if data:
                        st.markdown(
                            f'<img src="{data}" style="width:100%;border-radius:4px" '
                            f'title="{r["file_name"]}" />',
                            unsafe_allow_html=True,
                        )
                    else:
                        st.caption("🖼 (no preview)")
                    st.caption(
                        f"{r['file_name']}  \n"
                        f"{fmt_bytes(r['size_bytes'])}  \n"
                        f"`{r['source_path']}`"
                    )
            if len(rows) > 60:
                st.caption(f"...and {len(rows)-60} more")
        else:
            for r in rows[:50]:
                st.code(
                    f"{r['effective_time'] or ''}  "
                    f"{fmt_bytes(r['size_bytes'])}  "
                    f"{r['source_path']}",
                    language="text",
                )
            if len(rows) > 50:
                st.caption(f"...and {len(rows)-50} more")


def tab_dupes(f: dict) -> None:
    st.subheader("Exact duplicates (SHA256)")
    min_mb = st.slider("Min size per file (MB)", 0.0, 100.0, 1.0, step=0.5)
    groups = exact_dupes(f["db_path"], int(min_mb * 1024 * 1024))
    if not groups:
        st.info("No duplicate groups match. Did you run `scan --compute-hash` or `rehash`?")
        return
    total_reclaim = sum(
        g["total_bytes"] - (g["total_bytes"] // g["n"]) for g in groups
    )
    st.metric(
        f"{len(groups)} group(s)",
        fmt_bytes(total_reclaim) + " reclaimable",
    )
    show = st.number_input("Show top N groups", min_value=5, max_value=500, value=30)
    for g in groups[: int(show)]:
        with st.expander(
            f"sha256={g['sha256'][:16]}…  count={g['n']}  "
            f"total={fmt_bytes(g['total_bytes'])}"
        ):
            rows = files_by_ids(f["db_path"], g["ids"])
            for r in rows:
                st.code(
                    f"[{(r['effective_time'] or '')[:19]}]  "
                    f"{r['device_id']}  {r['source_path']}",
                    language="text",
                )


def tab_stats(f: dict) -> None:
    conn = _connect(f["db_path"])
    total = conn.execute(
        "SELECT COUNT(*) FROM files WHERE deleted=0"
    ).fetchone()[0]
    total_bytes = conn.execute(
        "SELECT SUM(COALESCE(size_bytes,0)) FROM files WHERE deleted=0"
    ).fetchone()[0]
    with_sha = conn.execute(
        "SELECT COUNT(*) FROM files WHERE deleted=0 AND sha256 IS NOT NULL"
    ).fetchone()[0]
    with_phash = conn.execute(
        "SELECT COUNT(*) FROM files WHERE deleted=0 AND phash IS NOT NULL"
    ).fetchone()[0]

    cols = st.columns(4)
    cols[0].metric("Total files", f"{total:,}")
    cols[1].metric("Total size", fmt_bytes(total_bytes))
    cols[2].metric("With SHA256", f"{with_sha:,}")
    cols[3].metric("With pHash", f"{with_phash:,}")

    st.subheader("Per device")
    rows = conn.execute(
        "SELECT device_id, COUNT(*) AS n, SUM(COALESCE(size_bytes,0)) AS bytes "
        "FROM files WHERE deleted=0 GROUP BY device_id ORDER BY n DESC"
    ).fetchall()
    df = pd.DataFrame([dict(r) for r in rows])
    if not df.empty:
        df["size"] = df["bytes"].apply(fmt_bytes)
        st.dataframe(df[["device_id", "n", "size"]], use_container_width=True)

    st.subheader("Per kind")
    rows = conn.execute(
        "SELECT kind, COUNT(*) AS n, SUM(COALESCE(size_bytes,0)) AS bytes "
        "FROM files WHERE deleted=0 GROUP BY kind ORDER BY n DESC"
    ).fetchall()
    df = pd.DataFrame([dict(r) for r in rows])
    if not df.empty:
        df["size"] = df["bytes"].apply(fmt_bytes)
        st.dataframe(df[["kind", "n", "size"]], use_container_width=True)

    st.subheader("Recent scan batches")
    rows = conn.execute(
        "SELECT batch_id, device_id, scanned, inserted, updated, errors, note "
        "FROM scan_batches ORDER BY batch_id DESC LIMIT 10"
    ).fetchall()
    if rows:
        st.dataframe(pd.DataFrame([dict(r) for r in rows]), use_container_width=True)


def main() -> None:
    f = sidebar(str(DEFAULT_DB))
    st.title("📇 device_archive_tool")
    st.caption(
        f"Port 8768 · DB: `{f['db_path']}` · "
        f"devices={len(f['devices'])} kinds={f['kinds']}"
    )
    tabs = st.tabs(["🕰 Timeline", "🔁 Dupes", "📊 Stats"])
    with tabs[0]:
        tab_timeline(f)
    with tabs[1]:
        tab_dupes(f)
    with tabs[2]:
        tab_stats(f)


if __name__ == "__main__":
    main()
