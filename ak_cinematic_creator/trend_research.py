"""Research module: evidence-labelled trend and hashtag notes.

We never scrape private accounts or bypass login. The only network action is
fetching a URL the user explicitly provides, extracting hashtags/keywords, and
storing them as ``example``-level evidence (never ``verified`` trending).
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests

from .config import Settings
from .database import connect, fetch_all, fetch_one, utc_now

# Curated, evergreen tag pool. These are NOT claimed to be trending — they are
# relevant, publicly known tags for this niche. Evidence level: "manual".
CURATED_HASHTAGS = {
    "Theni / Tamil Nadu": [
        "#theni", "#theninadu", "#tamilnadu", "#tamilnadutourism", "#madurai",
        "#kodaikanal", "#ooty", "#westernghats", "#tamilculture",
    ],
    "Cinematic / visual": [
        "#cinematic", "#cinematography", "#moodygrams", "#visualstorytelling",
        "#filmphotography", "#mood", "#lightandshadow", "#visualdiary",
    ],
    "Lifestyle / creator": [
        "#lifestyle", "#creatorlife", "#tamilcreator", "#vibewithak", "#dailyvibes",
        "#softlife", "#momentsofmine", "#aesthetic", "#contentcreator",
    ],
}

_RATE_LIMIT_SECONDS = 5.0
_last_fetch = {"ts": 0.0}


def add_note(settings: Settings, *, title: str, source_url: str | None, source_type: str, evidence: str, notes: str, tags: str, observed_at: str | None = None) -> int:
    conn = connect(settings.db_path)
    try:
        cur = conn.execute(
            """INSERT INTO research_notes (title, source_url, source_type, evidence, observed_at, notes, tags, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (title.strip(), source_url, source_type, evidence, observed_at, notes.strip(), tags.strip(), utc_now()),
        )
        return int(cur.lastrowid)
    finally:
        conn.close()


def list_notes(settings: Settings, limit: int = 100) -> list[dict]:
    rows = fetch_all(settings.db_path, "SELECT * FROM research_notes ORDER BY id DESC LIMIT ?", (limit,))
    return [dict(r) for r in rows]


def delete_note(settings: Settings, note_id: int) -> bool:
    conn = connect(settings.db_path)
    try:
        cur = conn.execute("DELETE FROM research_notes WHERE id = ?", (note_id,))
        return cur.rowcount > 0
    finally:
        conn.close()


def curated_hashtags() -> dict[str, list[str]]:
    return {k: list(v) for k, v in CURATED_HASHTAGS.items()}


def fetch_public_page(settings: Settings, url: str) -> dict:
    """Fetch a user-provided public URL and extract hashtags/keywords.

    Returns a dict with success, title-ish, hashtags, error. Stores a note.
    """
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return {"ok": False, "error": "invalid URL"}
    # rate limit
    now = time.monotonic()
    if now - _last_fetch["ts"] < _RATE_LIMIT_SECONDS:
        return {"ok": False, "error": "rate limited — wait a few seconds"}
    _last_fetch["ts"] = now

    # robots.txt check (best effort)
    try:
        rp = RobotFileParser()
        rp.set_url(f"{parsed.scheme}://{parsed.netloc}/robots.txt")
        rp.read()
        if not rp.can_fetch("AKCinematicCreatorAI/1.0", url):
            return {"ok": False, "error": "robots.txt disallows fetching this URL"}
    except Exception:
        pass

    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": "AKCinematicCreatorAI/1.0 (research)"})
        resp.raise_for_status()
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {type(exc).__name__}"}

    text = resp.text or ""
    hashtags = sorted(set(re.findall(r"#[A-Za-z0-9_]+", text)))[:40]
    # crude title
    title_match = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    page_title = title_match.group(1).strip() if title_match else parsed.netloc

    note_id = add_note(
        settings,
        title=f"Public page: {page_title[:80]}",
        source_url=url,
        source_type="public_page",
        evidence="example",
        notes=f"Hashtags found: {', '.join(hashtags) if hashtags else '(none)'}\n\n"
              f"NOTE: extracted automatically from a public page. Evidence level is 'example', "
              f"not verified trending. Review before use.",
        tags=",".join(hashtags[:10]),
        observed_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    return {"ok": True, "title": page_title, "hashtags": hashtags, "note_id": note_id}
