"""Analytics: publishing history + authorised metrics only.

Numbers come from the local DB (always available) and, when Instagram is
connected, from the official Insights API. We never invent metrics.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta

from .config import Settings
from .database import connect, fetch_all, fetch_one, utc_now


def publishing_summary(settings: Settings) -> dict:
    rows = fetch_all(settings.db_path, "SELECT p.*, m.filename FROM posts p LEFT JOIN media_files m ON m.id = p.media_id ORDER BY p.created_at DESC")
    posts = [dict(r) for r in rows]
    published = [p for p in posts if p["status"] == "published"]
    skipped = [p for p in posts if p["status"] in {"skipped", "rejected"}]
    failed = [p for p in posts if p["status"] == "failed"]

    # posts per day (IST)
    per_day = Counter()
    for p in published:
        try:
            dt = datetime.fromisoformat(p["published_at"].replace("Z", "+00:00")).astimezone(settings.tz)
            per_day[dt.date().isoformat()] += 1
        except (ValueError, AttributeError):
            continue

    # format performance (image vs video) — based on published posts
    format_counts = Counter()
    format_engagement = defaultdict(lambda: {"likes": 0, "comments": 0, "reach": 0, "n": 0})
    for p in published:
        media = fetch_one(settings.db_path, "SELECT kind FROM media_files WHERE id = ?", (p["media_id"],))
        kind = media["kind"] if media else "unknown"
        format_counts[kind] += 1

    # hashtag usage
    tag_counter = Counter()
    for p in posts:
        for tag in (p.get("hashtags") or "").split():
            tag_counter[tag] += 1

    # caption length distribution (rough)
    avg_caption_len = 0
    if published:
        avg_caption_len = round(sum(len((p.get("caption_english") or "")) for p in published) / len(published))

    return {
        "total_posts": len(posts),
        "published": len(published),
        "skipped": len(skipped),
        "failed": len(failed),
        "draft": len([p for p in posts if p["status"] == "draft"]),
        "pending": len([p for p in posts if p["status"] == "pending_approval"]),
        "approved": len([p for p in posts if p["status"] == "approved"]),
        "per_day": dict(sorted(per_day.items())),
        "format_counts": dict(format_counts),
        "top_hashtags": tag_counter.most_common(15),
        "avg_caption_len": avg_caption_len,
        "recent_published": published[:10],
    }


def refresh_metrics(settings: Settings) -> dict:
    """Fetch insights for published posts if Instagram is connected.

    Returns a summary dict. Stores snapshots in analytics_snapshots.
    Does nothing (returns not_connected) otherwise.
    """
    if not settings.instagram_configured:
        return {"status": "not_connected", "updated": 0}

    published = fetch_all(settings.db_path, "SELECT id, ig_media_id FROM posts WHERE status='published' AND ig_media_id IS NOT NULL")
    updated = 0
    errors = 0
    for row in published:
        ig_id = row["ig_media_id"]
        if ig_id.startswith("DEMO-"):
            continue
        try:
            from .instagram_publisher import _get

            data = _get(settings, ig_id, {"fields": "like_count,comments_count"})
            likes = data.get("like_count")
            comments = data.get("comments_count")
            conn = connect(settings.db_path)
            try:
                conn.execute(
                    """INSERT INTO analytics_snapshots (post_id, captured_at, source, likes, comments, raw_json)
                       VALUES (?,?,?,?,?,?)
                       ON CONFLICT(post_id, captured_at, source) DO NOTHING""",
                    (row["id"], utc_now(), "instagram_graph", likes, comments, __import__("json").dumps(data)),
                )
                updated += 1
            finally:
                conn.close()
        except Exception:
            errors += 1
    return {"status": "ok", "updated": updated, "errors": errors}


def weekly_observations(settings: Settings) -> list[str]:
    """Rule-based weekly observations — never invents numbers."""
    summary = publishing_summary(settings)
    obs = []
    if summary["published"] == 0:
        obs.append("No posts published yet. Approve and publish your first post to start tracking.")
        return obs
    if summary["published"] < 3:
        obs.append(f"Only {summary['published']} post(s) published so far — keep a steady rhythm.")
    # format observation
    fc = summary["format_counts"]
    if fc:
        top = max(fc.items(), key=lambda kv: kv[1])
        obs.append(f"Most published format: {top[0]} ({top[1]} post(s)).")
    # hashtag observation
    if summary["top_hashtags"]:
        obs.append(f"Most used hashtag: {summary['top_hashtags'][0][0]} ({summary['top_hashtags'][0][1]} uses).")
    # consistency
    if len(summary["per_day"]) >= 2:
        obs.append(f"Posted on {len(summary['per_day'])} distinct day(s).")
    if summary["failed"] > 0:
        obs.append(f"{summary['failed']} post(s) failed to publish — check the logs.")
    return obs


def content_suggestions(settings: Settings) -> list[str]:
    """Simple, honest content suggestions based on local data."""
    summary = publishing_summary(settings)
    suggestions = []
    if summary["published"] == 0:
        suggestions.append("Start with one high-quality cinematic post this week.")
    fc = summary["format_counts"]
    if fc.get("image", 0) > 0 and fc.get("video", 0) == 0:
        suggestions.append("You have published images but no videos yet — try a short cinematic reel.")
    if fc.get("video", 0) > 0 and fc.get("image", 0) == 0:
        suggestions.append("Mix in a still photo post for variety.")
    if summary["avg_caption_len"] and summary["avg_caption_len"] < 80:
        suggestions.append("Captions are short on average — consider adding a bit more story.")
    suggestions.append("Keep captions authentic and specific to Theni/Tamil Nadu; avoid generic AI phrasing.")
    return suggestions
