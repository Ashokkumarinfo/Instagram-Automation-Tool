"""Database tests: schema, idempotency, and approval-safety constraints."""

from __future__ import annotations

import sqlite3

import pytest

from ak_cinematic_creator.database import (
    SCHEMA_VERSION,
    fetch_all,
    fetch_one,
    get_schema_version,
    init_db,
    json_dumps,
    json_loads,
    log_event,
    session,
    setting_get,
    setting_set,
    utc_now,
)


def test_schema_created(db_path):
    assert get_schema_version(db_path) == SCHEMA_VERSION
    tables = {r["name"] for r in fetch_all(db_path, "SELECT name FROM sqlite_master WHERE type='table'")}
    expected = {
        "media_files",
        "posts",
        "caption_options",
        "publish_attempts",
        "notifications",
        "events",
        "scan_runs",
        "research_notes",
        "analytics_snapshots",
        "app_settings",
        "schema_meta",
    }
    assert expected <= tables


def test_init_is_idempotent(db_path):
    init_db(db_path)
    init_db(db_path)
    assert get_schema_version(db_path) == SCHEMA_VERSION
    rows = fetch_all(db_path, "SELECT key FROM app_settings")
    assert any(r["key"] == "automation_paused" for r in rows)


def test_wal_and_foreign_keys(db_path):
    with session(db_path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_media_requires_valid_kind(db_path):
    with pytest.raises(sqlite3.IntegrityError):
        with session(db_path) as conn:
            conn.execute(
                "INSERT INTO media_files (path, filename, extension, kind, size_bytes, sha256,"
                " first_seen_at, last_seen_at) VALUES (?,?,?,?,?,?,?,?)",
                ("x.pdf", "x.pdf", ".pdf", "document", 10, "b" * 64, utc_now(), utc_now()),
            )


def test_post_requires_existing_media(db_path):
    with pytest.raises(sqlite3.IntegrityError):
        with session(db_path) as conn:
            conn.execute(
                "INSERT INTO posts (media_id, created_at, updated_at) VALUES (?,?,?)",
                (9999, utc_now(), utc_now()),
            )


def test_only_one_active_post_per_media(db_path, sample_media):
    with session(db_path) as conn:
        conn.execute(
            "INSERT INTO posts (media_id, status, created_at, updated_at) VALUES (?,?,?,?)",
            (sample_media, "pending_approval", utc_now(), utc_now()),
        )
    with pytest.raises(sqlite3.IntegrityError):
        with session(db_path) as conn:
            conn.execute(
                "INSERT INTO posts (media_id, status, created_at, updated_at) VALUES (?,?,?,?)",
                (sample_media, "draft", utc_now(), utc_now()),
            )


def test_terminal_post_allows_a_new_one(db_path, sample_media):
    with session(db_path) as conn:
        conn.execute(
            "INSERT INTO posts (media_id, status, created_at, updated_at) VALUES (?,?,?,?)",
            (sample_media, "skipped", utc_now(), utc_now()),
        )
        conn.execute(
            "INSERT INTO posts (media_id, status, created_at, updated_at) VALUES (?,?,?,?)",
            (sample_media, "pending_approval", utc_now(), utc_now()),
        )
    count = fetch_one(db_path, "SELECT COUNT(*) AS n FROM posts WHERE media_id=?", (sample_media,))["n"]
    assert count == 2


def test_duplicate_instagram_media_id_rejected(db_path, sample_media):
    with session(db_path) as conn:
        conn.execute(
            "INSERT INTO posts (media_id, status, ig_media_id, created_at, updated_at) VALUES (?,?,?,?,?)",
            (sample_media, "published", "1789", utc_now(), utc_now()),
        )
    with pytest.raises(sqlite3.IntegrityError):
        with session(db_path) as conn:
            conn.execute(
                "INSERT INTO posts (media_id, status, ig_media_id, created_at, updated_at) VALUES (?,?,?,?,?)",
                (sample_media, "published", "1789", utc_now(), utc_now()),
            )


def test_session_rolls_back_on_error(db_path):
    with pytest.raises(RuntimeError):
        with session(db_path) as conn:
            conn.execute(
                "INSERT INTO app_settings(key, value, updated_at) VALUES (?,?,?)",
                ("rollback_probe", "1", utc_now()),
            )
            raise RuntimeError("boom")
    assert setting_get(db_path, "rollback_probe") is None


def test_settings_roundtrip(db_path):
    setting_set(db_path, "slot_1", "20:30")
    assert setting_get(db_path, "slot_1") == "20:30"
    setting_set(db_path, "slot_1", "21:15")
    assert setting_get(db_path, "slot_1") == "21:15"
    assert setting_get(db_path, "missing", "fallback") == "fallback"


def test_log_event_and_json_helpers(db_path):
    log_event(db_path, "scan", "found 3 files", meta={"added": 3})
    row = fetch_one(db_path, "SELECT * FROM events ORDER BY id DESC LIMIT 1")
    assert row["category"] == "scan"
    assert json_loads(row["meta_json"]) == {"added": 3}

    assert json_dumps({"a": "தமிழ்"}) == '{"a":"தமிழ்"}'
    assert json_loads("not json", {"safe": True}) == {"safe": True}
