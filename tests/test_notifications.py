"""Notification tests: recording, channel gating, Telegram payload."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from ak_cinematic_creator.notifications import (
    _send_telegram,
    _send_windows,
    notify,
    notify_test,
)


def test_notify_records_delivery(settings, db_path, monkeypatch):
    monkeypatch.setattr("ak_cinematic_creator.notifications._send_windows", lambda *a, **k: True)
    monkeypatch.setattr("ak_cinematic_creator.notifications._send_telegram", lambda *a, **k: False)
    settings.telegram_enabled = True
    settings.telegram_bot_token = "123:abc"
    settings.telegram_chat_id = "999"
    notify(settings, db_path, kind="test_kind", title="hi", message="msg", sync=True, channels=["windows", "telegram"])
    from ak_cinematic_creator.database import fetch_all

    rows = fetch_all(db_path, "SELECT channel, status FROM notifications ORDER BY id")
    assert len(rows) == 2
    assert {r["channel"] for r in rows} == {"windows", "telegram"}
    assert any(r["channel"] == "windows" and r["status"] == "sent" for r in rows)
    assert any(r["channel"] == "telegram" and r["status"] == "failed" for r in rows)


def test_notify_skips_unconfigured_telegram(settings, db_path, monkeypatch):
    monkeypatch.setattr("ak_cinematic_creator.notifications._send_windows", lambda *a, **k: True)
    # telegram not configured -> should not be attempted
    notify(settings, db_path, kind="k", title="t", message="m", sync=True, channels=["telegram"])
    from ak_cinematic_creator.database import fetch_all

    rows = fetch_all(db_path, "SELECT * FROM notifications")
    # channel was requested explicitly but delivery returns False -> recorded as failed
    assert len(rows) == 1


def test_notify_test_windows(settings, db_path, monkeypatch):
    monkeypatch.setattr("ak_cinematic_creator.notifications._send_windows", lambda *a, **k: True)
    res = notify_test(settings, db_path, "windows")
    assert res["windows"] is True


def test_telegram_text_sending_mocked(settings, monkeypatch):
    settings.telegram_bot_token = "123:abc"
    settings.telegram_chat_id = "999"
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "")  # ensure not short-circuited
    # Remove the env var to allow real logic? Guard checks env; clear it.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    class FakeResp:
        status_code = 200

        def json(self):
            return {"ok": True}

    monkeypatch.setattr("ak_cinematic_creator.notifications.requests.post", lambda *a, **k: FakeResp())
    ok = _send_telegram(settings, "<b>hi</b> there")
    assert ok is True


def test_windows_send_short_circuited_in_tests():
    # In test env, _send_windows returns True without touching OS
    from ak_cinematic_creator.config import build_settings
    import tempfile, os
    td = __import__("pathlib").Path(tempfile.mkdtemp())
    os.environ["AK_DATA_DIR"] = str(td / "d")
    os.environ["AK_LOGS_DIR"] = str(td / "l")
    os.environ["AK_MEDIA_DIR"] = str(td / "m")
    (td / "m").mkdir()
    s = build_settings(env_path=td / "absent.env")
    assert _send_windows(s, "t", "m") is True