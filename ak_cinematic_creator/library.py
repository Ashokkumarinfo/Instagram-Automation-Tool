"""Read-side queries for the dashboard and content library."""

from __future__ import annotations

from datetime import datetime

from .config import Settings
from .database import fetch_all, fetch_one, read_only


def _row_to_dict(row) -> dict:
    return {key: row[key] for key in row.keys()}


def media_counts(db_path) -> dict:
    rows = fetch_all(db_path, "SELECT state, kind, COUNT(*) AS n FROM media_files GROUP BY state, kind")
    counts = {"total": 0, "images": 0, "videos": 0, "duplicates": 0, "analyzed": 0, "detected": 0, "error": 0}
    for row in rows:
        n = int(row["n"])
        counts["total"] += n
        if row["kind"] == "image":
            counts["images"] += n
        else:
            counts["videos"] += n
        if row["state"] == "duplicate":
            counts["duplicates"] += n
        elif row["state"] == "analyzed":
            counts["analyzed"] += n
        elif row["state"] == "detected":
            counts["detected"] += n
        elif row["state"] == "error":
            counts["error"] += n
    return counts


def list_media(
    db_path,
    *,
    kind: str | None = None,
    state: str | None = None,
    query: str | None = None,
    page: int = 1,
    per_page: int = 24,
) -> tuple[list[dict], int]:
    where = []
    params: list = []
    if kind in {"image", "video"}:
        where.append("kind = ?")
        params.append(kind)
    if state:
        where.append("state = ?")
        params.append(state)
    if query:
        where.append("filename LIKE ?")
        params.append(f"%{query}%")
    clause = ("WHERE " + " AND ".join(where)) if where else ""

    total = fetch_one(db_path, f"SELECT COUNT(*) AS n FROM media_files {clause}", params)["n"]
    offset = max(0, (page - 1) * per_page)
    rows = fetch_all(
        db_path,
        f"""SELECT id, path, filename, kind, size_bytes, state, width, height,
                   aspect_ratio, quality_status, quality_score, first_seen_at, analyzed_at
            FROM media_files {clause}
            ORDER BY first_seen_at DESC, id DESC
            LIMIT ? OFFSET ?""",
        params + [per_page, offset],
    )
    return [_row_to_dict(r) for r in rows], int(total)


def get_media(db_path, media_id: int) -> dict | None:
    row = fetch_one(db_path, "SELECT * FROM media_files WHERE id = ?", (media_id,))
    return _row_to_dict(row) if row else None


def recent_events(db_path, limit: int = 12) -> list[dict]:
    rows = fetch_all(
        db_path,
        """SELECT id, level, category, message, post_id, media_id, created_at
           FROM events ORDER BY id DESC LIMIT ?""",
        (limit,),
    )
    return [_row_to_dict(r) for r in rows]


def recent_scans(db_path, limit: int = 6) -> list[dict]:
    rows = fetch_all(
        db_path,
        "SELECT id, trigger, started_at, finished_at, files_seen, files_added, duplicates, errors FROM scan_runs ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    return [_row_to_dict(r) for r in rows]


def today_posts(db_path, tz) -> list[dict]:
    from datetime import datetime, timezone

    now = datetime.now(tz)
    rows = fetch_all(
        db_path,
        """SELECT p.id, p.status, p.scheduled_at, p.approved_at, p.published_at,
                  p.created_at, m.filename, m.kind, m.path
           FROM posts p JOIN media_files m ON m.id = p.media_id
           ORDER BY p.created_at DESC LIMIT 100""",
    )
    out = []
    for r in rows:
        row = _row_to_dict(r)
        marker = row.get("scheduled_at") or row.get("created_at") or ""
        try:
            dt = datetime.fromisoformat(marker.replace("Z", "+00:00")).astimezone(tz)
        except (ValueError, AttributeError):
            continue
        if dt.date() == now.date():
            out.append(row)
    return out


def post_counts(db_path) -> dict:
    rows = fetch_all(db_path, "SELECT status, COUNT(*) AS n FROM posts GROUP BY status")
    counts = {r["status"]: int(r["n"]) for r in rows}
    counts["total"] = sum(counts.values())
    return counts


def dashboard_summary(db_path, tz) -> dict:
    return {
        "media": media_counts(db_path),
        "posts": post_counts(db_path),
        "today": today_posts(db_path, tz),
        "events": recent_events(db_path, 10),
        "scans": recent_scans(db_path, 5),
    }
