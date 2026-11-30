r"""Shared pytest fixtures.

Every test runs against a throwaway media folder, data dir and SQLite file so
nothing touches the real ``D:\Instagram Posts`` or ``data/ak_creator.db``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ak_cinematic_creator.config import build_settings


@pytest.fixture()
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    media = tmp_path / "posts"
    media.mkdir()
    data = tmp_path / "data"
    logs = tmp_path / "logs"

    monkeypatch.setenv("AK_MEDIA_DIR", str(media))
    monkeypatch.setenv("AK_DATA_DIR", str(data))
    monkeypatch.setenv("AK_LOGS_DIR", str(logs))
    monkeypatch.setenv("AK_DB_PATH", str(data / "test.db"))
    monkeypatch.setenv("AK_SECRET_KEY", "test-secret-key-do-not-use-in-prod")
    monkeypatch.setenv("AK_SLOTS", "20:30,22:00")
    monkeypatch.setenv("AK_MAX_POSTS_PER_DAY", "2")
    monkeypatch.setenv("AK_DEMO_MODE", "true")
    monkeypatch.setenv("TELEGRAM_ENABLED", "false")
    monkeypatch.setenv("OLLAMA_MODEL", "")
    monkeypatch.setenv("IG_USER_ID", "")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "")

    return build_settings(env_path=tmp_path / "absent.env")


@pytest.fixture()
def db_path(settings):
    from ak_cinematic_creator.database import init_db

    init_db(settings.db_path)
    return settings.db_path


@pytest.fixture()
def sample_media(db_path):
    """Insert one analysed image row and return its id."""
    from ak_cinematic_creator.database import session, utc_now

    with session(db_path) as conn:
        cur = conn.execute(
            """INSERT INTO media_files
               (path, filename, extension, kind, size_bytes, sha256,
                width, height, aspect_ratio, quality_status, quality_score,
                state, first_seen_at, last_seen_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                r"D:\Instagram Posts\the.mp4",
                "the.mp4",
                ".mp4",
                "video",
                12_345_678,
                "a" * 64,
                1080,
                1920,
                "9:16",
                "ok",
                88,
                "analyzed",
                utc_now(),
                utc_now(),
            ),
        )
        return cur.lastrowid
