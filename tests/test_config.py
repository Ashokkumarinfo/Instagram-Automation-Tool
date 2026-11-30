"""Config tests: defaults, validation, secret masking."""

from __future__ import annotations

from pathlib import Path

import pytest

from ak_cinematic_creator.config import build_settings, ensure_runtime_dirs


def test_defaults_and_paths(settings):
    assert settings.media_dir.name == "posts"
    assert settings.db_path.name == "test.db"
    assert settings.slots == ("20:30", "22:00")
    assert settings.max_posts_per_day == 2
    assert settings.demo_mode is True
    assert settings.tz.key == "Asia/Kolkata"


def test_masked_never_contains_secrets(settings):
    view = settings.masked()
    rendered = repr(view)
    assert settings.secret_key not in rendered
    assert "test-secret-key-do-not-use-in-prod" not in rendered
    assert view["telegram_configured"] is False
    assert view["instagram_configured"] is False


def test_instagram_configured_requires_public_url(settings, monkeypatch):
    monkeypatch.setenv("IG_USER_ID", "17841400000000000")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "EAAG" + "x" * 40)
    s = build_settings(env_path=Path("nope.env"))
    assert s.instagram_configured is False  # PUBLIC_BASE_URL still missing
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.test")
    s2 = build_settings(env_path=Path("nope.env"))
    assert s2.instagram_configured is True


def test_slots_validation(monkeypatch):
    monkeypatch.setenv("AK_SLOTS", "20:30, 22:00")
    s = build_settings(env_path=Path("nope.env"))
    assert s.slots == ("20:30", "22:00")

    monkeypatch.setenv("AK_SLOTS", "25:00")
    with pytest.raises(ValueError):
        build_settings(env_path=Path("nope.env"))

    monkeypatch.setenv("AK_SLOTS", "8pm")
    with pytest.raises(ValueError):
        build_settings(env_path=Path("nope.env"))


def test_bad_port_rejected(monkeypatch):
    monkeypatch.setenv("AK_PORT", "99999")
    with pytest.raises(ValueError):
        build_settings(env_path=Path("nope.env"))


def test_daily_limit_is_clamped(monkeypatch):
    monkeypatch.setenv("AK_MAX_POSTS_PER_DAY", "7")
    assert build_settings(env_path=Path("nope.env")).max_posts_per_day == 2
    monkeypatch.setenv("AK_MAX_POSTS_PER_DAY", "0")
    assert build_settings(env_path=Path("nope.env")).max_posts_per_day == 1


def test_runtime_dirs_created(settings):
    ensure_runtime_dirs(settings)
    for path in (
        settings.data_dir,
        settings.logs_dir,
        settings.cache_dir,
        settings.thumb_dir,
        settings.preview_dir,
        settings.publish_copy_dir,
    ):
        assert path.is_dir()
    # The media folder must never be created or modified by the app.
    assert settings.media_dir.is_dir()


def test_secret_key_persists_across_builds(tmp_path, monkeypatch):
    monkeypatch.setenv("AK_DATA_DIR", str(tmp_path / "d"))
    monkeypatch.delenv("AK_SECRET_KEY", raising=False)
    first = build_settings(env_path=tmp_path / "absent.env").secret_key
    second = build_settings(env_path=tmp_path / "absent.env").secret_key
    assert first == second
    assert len(first) > 20


def test_warning_when_media_dir_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("AK_MEDIA_DIR", str(tmp_path / "does-not-exist"))
    s = build_settings(env_path=tmp_path / "absent.env")
    assert any("Media folder not found" in w for w in s.warnings)
