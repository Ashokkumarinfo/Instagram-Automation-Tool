"""SQLite persistence layer for AK Cinematic Creator AI.

Design notes
------------
* One writer-friendly connection helper per operation; WAL mode so the web
  dashboard can read while the scanner writes.
* Timestamps are stored as UTC ISO-8601 strings (``YYYY-MM-DDTHH:MM:SSZ``).
* Schema upgrades are applied through ``PRAGMA user_version`` so a future
  version can migrate without data loss.
* Approval safety is enforced *in the database*: a post cannot move to
  ``published`` unless its stored approval fingerprint matches the one written
  at publish time (see :func:`claim_post_for_publishing`).
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

SCHEMA_VERSION = 3

# Applied in order to databases created by an older version. Never edit an
# existing entry - append a new version instead.
MIGRATIONS: dict[int, tuple[str, ...]] = {
    2: (
        "ALTER TABLE media_files ADD COLUMN mtime_ns INTEGER",
        "ALTER TABLE media_files ADD COLUMN last_hash_at TEXT",
        "CREATE INDEX IF NOT EXISTS idx_media_duplicate ON media_files(duplicate_of_id)",
    ),
    3: (
        "ALTER TABLE media_files ADD COLUMN publish_copy_path TEXT",
    ),
}

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ---------------------------------------------------------------------
-- Media discovered in the watched folder
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS media_files (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    path              TEXT NOT NULL UNIQUE,
    filename          TEXT NOT NULL,
    extension         TEXT NOT NULL,
    kind              TEXT NOT NULL CHECK (kind IN ('image', 'video')),
    size_bytes        INTEGER NOT NULL,
    sha256            TEXT NOT NULL,
    duplicate_of_id   INTEGER REFERENCES media_files(id) ON DELETE SET NULL,

    width             INTEGER,
    height            INTEGER,
    aspect_ratio      TEXT,
    duration_seconds  REAL,
    fps               REAL,
    codec             TEXT,
    bitrate           INTEGER,
    has_audio         INTEGER,
    format_name       TEXT,

    quality_status    TEXT NOT NULL DEFAULT 'unknown'
                      CHECK (quality_status IN ('unknown', 'ok', 'warn', 'fail')),
    quality_score     INTEGER,
    issues_json       TEXT NOT NULL DEFAULT '[]',
    analysis_json     TEXT,

    thumb_path        TEXT,
    publish_copy_path TEXT,
    state             TEXT NOT NULL DEFAULT 'detected'
                      CHECK (state IN ('detected', 'analyzed', 'queued', 'published',
                                       'skipped', 'duplicate', 'error')),
    mtime_ns          INTEGER,
    last_hash_at      TEXT,

    first_seen_at     TEXT NOT NULL,
    last_seen_at      TEXT NOT NULL,
    analyzed_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_media_sha256 ON media_files(sha256);
CREATE INDEX IF NOT EXISTS idx_media_state  ON media_files(state);
CREATE INDEX IF NOT EXISTS idx_media_kind   ON media_files(kind);
CREATE INDEX IF NOT EXISTS idx_media_duplicate ON media_files(duplicate_of_id);

-- ---------------------------------------------------------------------
-- A post = one media item + one chosen caption + one approval lifecycle
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS posts (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    media_id             INTEGER NOT NULL REFERENCES media_files(id) ON DELETE RESTRICT,

    caption_tamil        TEXT NOT NULL DEFAULT '',
    caption_english      TEXT NOT NULL DEFAULT '',
    caption_tanglish     TEXT NOT NULL DEFAULT '',
    tagline              TEXT NOT NULL DEFAULT '',
    hashtags             TEXT NOT NULL DEFAULT '',
    cta                  TEXT NOT NULL DEFAULT '',
    location_tag         TEXT NOT NULL DEFAULT '',
    rationale            TEXT NOT NULL DEFAULT '',
    selected_option      INTEGER,

    revision             INTEGER NOT NULL DEFAULT 1,
    status               TEXT NOT NULL DEFAULT 'draft'
                         CHECK (status IN ('draft', 'pending_approval', 'approved',
                                           'publishing', 'published', 'failed',
                                           'skipped', 'rejected')),

    scheduled_at         TEXT,
    approved_at          TEXT,
    approval_fingerprint TEXT,
    approved_by          TEXT,

    publish_started_at   TEXT,
    published_at         TEXT,
    ig_container_id      TEXT,
    ig_media_id          TEXT,
    permalink            TEXT,

    attempt_count        INTEGER NOT NULL DEFAULT 0,
    last_error           TEXT,
    is_demo              INTEGER NOT NULL DEFAULT 0,

    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_posts_status    ON posts(status);
CREATE INDEX IF NOT EXISTS idx_posts_scheduled ON posts(scheduled_at);
CREATE INDEX IF NOT EXISTS idx_posts_media     ON posts(media_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_posts_ig_media
    ON posts(ig_media_id) WHERE ig_media_id IS NOT NULL;
-- At most one active (non-terminal) post per media item.
CREATE UNIQUE INDEX IF NOT EXISTS ux_posts_active_media
    ON posts(media_id)
    WHERE status IN ('draft', 'pending_approval', 'approved', 'publishing');

-- ---------------------------------------------------------------------
-- The three generated caption options per generation pass
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS caption_options (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id       INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    option_index  INTEGER NOT NULL,
    caption_tamil   TEXT NOT NULL DEFAULT '',
    caption_english TEXT NOT NULL DEFAULT '',
    caption_tanglish TEXT NOT NULL DEFAULT '',
    tagline       TEXT NOT NULL DEFAULT '',
    hashtags      TEXT NOT NULL DEFAULT '',
    cta           TEXT NOT NULL DEFAULT '',
    location_tag  TEXT NOT NULL DEFAULT '',
    rationale     TEXT NOT NULL DEFAULT '',
    model         TEXT NOT NULL DEFAULT '',
    generation    INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_caption_options_post ON caption_options(post_id, generation);

-- ---------------------------------------------------------------------
-- Publish attempts (audit trail; never overwritten)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS publish_attempts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id        INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    attempt_no     INTEGER NOT NULL,
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    result         TEXT NOT NULL DEFAULT 'running'
                   CHECK (result IN ('running', 'success', 'failed', 'aborted')),
    http_status    INTEGER,
    error_code     TEXT,
    error_message  TEXT,
    container_id   TEXT,
    ig_media_id    TEXT,
    detail_json    TEXT
);
CREATE INDEX IF NOT EXISTS idx_publish_attempts_post ON publish_attempts(post_id);

-- ---------------------------------------------------------------------
-- Notifications + audit events
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS notifications (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id    INTEGER REFERENCES posts(id) ON DELETE SET NULL,
    channel    TEXT NOT NULL CHECK (channel IN ('windows', 'telegram', 'dashboard')),
    kind       TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('sent', 'failed', 'skipped')),
    detail     TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    level      TEXT NOT NULL DEFAULT 'info',
    category   TEXT NOT NULL,
    message    TEXT NOT NULL,
    post_id    INTEGER REFERENCES posts(id) ON DELETE SET NULL,
    media_id   INTEGER REFERENCES media_files(id) ON DELETE SET NULL,
    meta_json  TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at DESC);

-- ---------------------------------------------------------------------
-- Folder scan history
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS scan_runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger      TEXT NOT NULL DEFAULT 'manual',
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    files_seen   INTEGER NOT NULL DEFAULT 0,
    files_added  INTEGER NOT NULL DEFAULT 0,
    duplicates   INTEGER NOT NULL DEFAULT 0,
    errors       INTEGER NOT NULL DEFAULT 0,
    detail       TEXT
);

-- ---------------------------------------------------------------------
-- Research notes (manual + verified public data only)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_notes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL,
    source_url   TEXT,
    source_type  TEXT NOT NULL DEFAULT 'manual'
                 CHECK (source_type IN ('manual', 'public_api', 'public_page')),
    evidence     TEXT NOT NULL DEFAULT 'manual'
                 CHECK (evidence IN ('verified', 'example', 'estimate', 'manual')),
    observed_at  TEXT,
    notes        TEXT NOT NULL DEFAULT '',
    tags         TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL
);

-- ---------------------------------------------------------------------
-- Analytics snapshots (only from authorised API data)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS analytics_snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id     INTEGER REFERENCES posts(id) ON DELETE CASCADE,
    captured_at TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'instagram_graph',
    reach       INTEGER,
    impressions INTEGER,
    likes       INTEGER,
    comments    INTEGER,
    saves       INTEGER,
    shares      INTEGER,
    plays       INTEGER,
    raw_json    TEXT,
    UNIQUE(post_id, captured_at, source)
);

-- ---------------------------------------------------------------------
-- Runtime-editable settings (schedule etc.)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def utc_now() -> str:
    """Current UTC time as ``2026-11-30T14:30:00Z``."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def json_loads(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a tuned connection. Caller closes it (or use :func:`session`)."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def session(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Connection context manager that commits on success, rolls back on error."""
    conn = connect(db_path)
    try:
        conn.execute("BEGIN")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


@contextmanager
def read_only(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


def init_db(db_path: str | Path) -> None:
    """Create the schema and apply forward migrations.

    A brand-new database is created at the latest schema version directly; an
    existing older database has each pending migration applied in order.
    """
    conn = connect(db_path)
    try:
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.executescript(SCHEMA_SQL)
        if current and current < SCHEMA_VERSION:
            for version in range(current + 1, SCHEMA_VERSION + 1):
                for statement in MIGRATIONS.get(version, ()):
                    try:
                        conn.execute(statement)
                    except sqlite3.OperationalError as exc:
                        # Columns added by hand or a partially applied migration.
                        if "duplicate column" not in str(exc).lower():
                            raise
        conn.execute(
            "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(SCHEMA_VERSION),),
        )
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.execute(
            "INSERT OR IGNORE INTO app_settings(key, value, updated_at) VALUES(?,?,?)",
            ("automation_paused", "0", utc_now()),
        )
    finally:
        conn.close()


def get_schema_version(db_path: str | Path) -> int:
    with read_only(db_path) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


# ---------------------------------------------------------------------------
# Small generic accessors
# ---------------------------------------------------------------------------
def setting_get(db_path: str | Path, key: str, default: str | None = None) -> str | None:
    with read_only(db_path) as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def setting_set(db_path: str | Path, key: str, value: str) -> None:
    with session(db_path) as conn:
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, utc_now()),
        )


def log_event_conn(
    conn: sqlite3.Connection,
    category: str,
    message: str,
    *,
    level: str = "info",
    post_id: int | None = None,
    media_id: int | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    """Append an audit event using an already-open connection.

    Needed when the caller holds a write transaction - opening a second
    connection there would block on SQLite's write lock.
    """
    try:
        conn.execute(
            "INSERT INTO events(level, category, message, post_id, media_id, meta_json, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (level, category, message[:2000], post_id, media_id, json_dumps(meta) if meta else None, utc_now()),
        )
    except sqlite3.Error:
        pass


def log_event(
    db_path: str | Path,
    category: str,
    message: str,
    *,
    level: str = "info",
    post_id: int | None = None,
    media_id: int | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    """Append to the processing/audit history. Never raises for logging issues."""
    try:
        with session(db_path) as conn:
            log_event_conn(
                conn, category, message, level=level, post_id=post_id, media_id=media_id, meta=meta
            )
    except sqlite3.Error:
        pass


def fetch_one(db_path: str | Path, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
    with read_only(db_path) as conn:
        return conn.execute(sql, params).fetchone()


def fetch_all(db_path: str | Path, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
    with read_only(db_path) as conn:
        return conn.execute(sql, params).fetchall()
