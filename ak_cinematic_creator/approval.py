"""Mandatory approval workflow.

Every post must pass through :func:`request_approval` -> explicit :func:`approve`
before it can be published. Approval is bound to a fingerprint of the media's
SHA-256 and the exact caption fields; if either changes, the approval is void
and the post returns to ``draft``.

Publishing is additionally gated by the daily limit and the pause flag.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime

from .config import Settings
from .database import connect, fetch_one, setting_get, utc_now

TERMINAL_STATUSES = {"published", "skipped", "rejected", "failed"}


def approval_fingerprint(media_sha256: str, post_row: dict) -> str:
    """Stable hash over media bytes + the exact caption that was approved."""
    payload = {
        "media_sha256": media_sha256 or "",
        "caption_tamil": post_row.get("caption_tamil", "") or "",
        "caption_english": post_row.get("caption_english", "") or "",
        "caption_tanglish": post_row.get("caption_tanglish", "") or "",
        "tagline": post_row.get("tagline", "") or "",
        "hashtags": post_row.get("hashtags", "") or "",
        "cta": post_row.get("cta", "") or "",
        "location_tag": post_row.get("location_tag", "") or "",
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _media_sha256(conn, media_id: int) -> str | None:
    row = conn.execute("SELECT sha256 FROM media_files WHERE id = ?", (media_id,)).fetchone()
    return row["sha256"] if row else None


def _post(conn, post_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    return dict(row) if row else None


def request_approval(settings: Settings, post_id: int) -> bool:
    """Move a draft post into the pending-approval queue and notify."""
    conn = connect(settings.db_path)
    try:
        post = _post(conn, post_id)
        if post is None:
            return False
        if post["status"] in TERMINAL_STATUSES or post["status"] == "publishing":
            return False
        if post["status"] == "approved":
            # already approved; nothing to do
            return True
        now = utc_now()
        cur = conn.execute(
            "UPDATE posts SET status='pending_approval', updated_at=? WHERE id=? AND status IN ('draft','pending_approval')",
            (now, post_id),
        )
        if cur.rowcount != 1:
            return False
    finally:
        conn.close()

    # notification (best effort)
    try:
        from .notifications import notify_approval_required

        media_row = fetch_one(settings.db_path, "SELECT filename FROM media_files m JOIN posts p ON p.media_id=m.id WHERE p.id=?", (post_id,))
        filename = media_row["filename"] if media_row else f"post #{post_id}"
        preview = (post.get("caption_english") or post.get("caption_tamil") or "")[:120]
        notify_approval_required(
            settings, settings.db_path, post_id=post_id, filename=filename,
            caption_preview=preview, dashboard_url=f"http://{settings.host}:{settings.port}/pending",
        )
    except Exception:
        pass
    return True


def approve(settings: Settings, post_id: int, *, note: str = "") -> tuple[bool, str]:
    """Approve a post. Returns (ok, reason)."""
    conn = connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        post = _post(conn, post_id)
        if post is None:
            return False, "post not found"
        if post["status"] not in ("draft", "pending_approval"):
            return False, f"cannot approve from status '{post['status']}'"
        sha = _media_sha256(conn, post["media_id"])
        if not sha:
            return False, "media missing"
        fp = approval_fingerprint(sha, post)
        now = utc_now()
        conn.execute(
            """UPDATE posts SET status='approved', approved_at=?, approval_fingerprint=?,
               approved_by='user', updated_at=? WHERE id=?""",
            (now, fp, now, post_id),
        )
        conn.commit()
        return True, "approved"
    finally:
        conn.close()


def reject(settings: Settings, post_id: int, *, note: str = "", skip: bool = False) -> bool:
    conn = connect(settings.db_path)
    try:
        post = _post(conn, post_id)
        if post is None or post["status"] in ("published", "publishing"):
            return False
        now = utc_now()
        status = "skipped" if skip else "rejected"
        cur = conn.execute(
            "UPDATE posts SET status=?, last_error=?, updated_at=? WHERE id=? AND status NOT IN ('publishing','published')",
            (status, note or None, now, post_id),
        )
        return cur.rowcount == 1
    finally:
        conn.close()


def can_publish(settings: Settings, post_id: int) -> tuple[bool, str]:
    """Gate used by the publisher. Returns (ok, reason)."""
    # pause check
    if setting_get(settings.db_path, "automation_paused", "0") == "1":
        return False, "automation is paused"
    conn = connect(settings.db_path)
    try:
        post = _post(conn, post_id)
        if post is None:
            return False, "post not found"
        if post["status"] != "approved":
            return False, f"post status is '{post['status']}', not approved"
        if not post["approval_fingerprint"]:
            return False, "no approval fingerprint"
        sha = _media_sha256(conn, post["media_id"])
        if not sha:
            return False, "media missing"
        current_fp = approval_fingerprint(sha, post)
        if current_fp != post["approval_fingerprint"]:
            return False, "media or caption changed after approval"
        # daily limit
        today_count = _published_today_count(conn, settings.tz)
        reserved = conn.execute("SELECT count(*) FROM posts WHERE status='publishing'").fetchone()[0]
        if today_count + reserved >= settings.max_posts_per_day:
            return False, f"daily limit reached ({today_count} published, {reserved} in progress)"
        return True, "ok"
    finally:
        conn.close()


def _published_today_count(conn, tz) -> int:
    rows = conn.execute("SELECT published_at FROM posts WHERE status='published' AND published_at IS NOT NULL").fetchall()
    today = datetime.now(tz).date()
    count = 0
    for r in rows:
        try:
            dt = datetime.fromisoformat(r["published_at"].replace("Z", "+00:00")).astimezone(tz)
            if dt.date() == today:
                count += 1
        except (ValueError, AttributeError):
            continue
    return count


def mark_publishing(settings: Settings, post_id: int, expected_fingerprint: str | None = None) -> bool:
    """Atomically move approved -> publishing. Returns False if not allowed."""
    conn = connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        ok, _ = can_publish(settings, post_id)
        if not ok:
            return False
        cur = conn.execute(
            """UPDATE posts SET status='publishing', publish_started_at=?, updated_at=?
               WHERE id=? AND status='approved' AND approval_fingerprint=COALESCE(?, approval_fingerprint)""",
            (utc_now(), utc_now(), post_id, expected_fingerprint),
        )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def mark_published(settings: Settings, post_id: int, *, ig_media_id: str, permalink: str | None = None, is_demo: bool = False) -> None:
    conn = connect(settings.db_path)
    try:
        conn.execute(
            """UPDATE posts SET status='published', published_at=?, ig_media_id=?, permalink=?,
               is_demo=?, updated_at=? WHERE id=?""",
            (utc_now(), ig_media_id, permalink, int(is_demo), utc_now(), post_id),
        )
    finally:
        conn.close()


def mark_failed(settings: Settings, post_id: int, error: str) -> None:
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE posts SET status='failed', last_error=?, attempt_count=attempt_count+1, updated_at=? WHERE id=?",
            (error[:1000], utc_now(), post_id),
        )
    finally:
        conn.close()


def pending_posts(settings: Settings) -> list[dict]:
    conn = connect(settings.db_path)
    try:
        rows = conn.execute(
            """SELECT p.*, m.filename, m.kind, m.path, m.quality_status, m.quality_score,
                      m.thumb_path, m.width, m.height
               FROM posts p JOIN media_files m ON m.id = p.media_id
               WHERE p.status IN ('draft','pending_approval')
               ORDER BY p.created_at DESC"""
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def approved_posts(settings: Settings) -> list[dict]:
    conn = connect(settings.db_path)
    try:
        rows = conn.execute(
            """SELECT p.*, m.filename, m.kind FROM posts p JOIN media_files m ON m.id=p.media_id
               WHERE p.status='approved' ORDER BY p.updated_at DESC"""
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
