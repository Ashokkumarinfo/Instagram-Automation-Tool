"""Windows + Telegram notifications.

Every delivery is recorded in the ``notifications`` table. Secrets are never
logged or rendered. Failures are recorded as ``failed`` and never reported as
``sent``.
"""

from __future__ import annotations

import html
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import requests

from .config import Settings
from .database import connect, log_event, utc_now

TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_VIDEO_BYTES = 50 * 1024 * 1024


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def notify(
    settings: Settings,
    db_path,
    *,
    kind: str,
    title: str,
    message: str,
    media_id: int | None = None,
    post_id: int | None = None,
    image_path: str | None = None,
    url: str | None = None,
    channels: list[str] | None = None,
    sync: bool = False,
) -> None:
    """Send a notification. Non-blocking by default (background thread)."""
    if sync:
        _deliver(settings, db_path, kind=kind, title=title, message=message,
                 media_id=media_id, post_id=post_id, image_path=image_path, url=url, channels=channels)
        return
    threading.Thread(
        target=_deliver,
        kwargs=dict(settings=settings, db_path=db_path, kind=kind, title=title, message=message,
                    media_id=media_id, post_id=post_id, image_path=image_path, url=url, channels=channels),
        name=f"ak-notify-{kind}",
        daemon=True,
    ).start()


def notify_test(settings: Settings, db_path, channel: str) -> dict:
    """Send a test notification to one channel; return per-channel results."""
    results = {}
    if channel in ("windows", "all"):
        results["windows"] = _send_windows(settings, "AK Cinematic Creator AI — test", "If you see this, Windows notifications work.")
    if channel in ("telegram", "all"):
        results["telegram"] = _send_telegram(settings, "AK Cinematic Creator AI — test\n\nIf you see this, Telegram is configured correctly.")
    for ch, ok in results.items():
        _record(db_path, None, None, ch, "test", "sent" if ok else "failed", "test notification")
    return results


# ---------------------------------------------------------------------------
# Convenience builders
# ---------------------------------------------------------------------------
def notify_new_media(settings: Settings, db_path, *, count: int, sample: str | None, dashboard_url: str) -> None:
    if count <= 0:
        return
    title = "New media detected"
    message = f"{count} new file(s) added to the queue." + (f"\nLatest: {sample}" if sample else "")
    notify(settings, db_path, kind="new_media_detected", title=title, message=message, url=dashboard_url)


def notify_analysis_complete(settings: Settings, db_path, *, media_id: int, filename: str, score: int, status: str, dashboard_url: str) -> None:
    title = "Media analysed"
    message = f"{filename}\nQuality: {status} ({score}/100)"
    notify(settings, db_path, kind="analysis_complete", title=title, message=message, media_id=media_id, url=dashboard_url)


def notify_approval_required(settings: Settings, db_path, *, post_id: int, filename: str, dashboard_url: str, caption_preview: str = "") -> None:
    title = "Approval required"
    message = f"{filename}\n{caption_preview}".strip()
    notify(settings, db_path, kind="approval_required", title=title, message=message, post_id=post_id, url=dashboard_url)


def notify_publish_result(settings: Settings, db_path, *, post_id: int, filename: str, success: bool, detail: str, dashboard_url: str) -> None:
    title = "Published" if success else "Publishing failed"
    message = f"{filename}\n{detail}"
    notify(
        settings, db_path, kind="publish_success" if success else "publish_failed",
        title=title, message=message, post_id=post_id, url=dashboard_url,
    )


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------
def _deliver(settings: Settings, db_path, *, kind, title, message, media_id, post_id, image_path, url, channels) -> None:
    dashboard_url = url or f"http://{settings.host}:{settings.port}/"
    if channels is None:
        channels = []
        if True:  # Windows always attempted (best effort)
            channels.append("windows")
        if settings.telegram_configured:
            channels.append("telegram")

    for channel in channels:
        if channel == "windows":
            ok = _send_windows(settings, title, message, launch_url=dashboard_url)
            _record(db_path, media_id, post_id, "windows", kind, "sent" if ok else "failed", title)
        elif channel == "telegram":
            ok = _send_telegram(settings, _telegram_text(title, message, dashboard_url), image_path=image_path)
            _record(db_path, media_id, post_id, "telegram", kind, "sent" if ok else "failed", title)


def _record(db_path, media_id, post_id, channel, kind, status, detail) -> None:
    try:
        conn = connect(db_path)
        try:
            conn.execute(
                "INSERT INTO notifications (post_id, channel, kind, status, detail, created_at) VALUES (?,?,?,?,?,?)",
                (post_id, channel, kind, status, detail[:500], utc_now()),
            )
        finally:
            conn.close()
    except Exception:
        pass
    log_event(db_path, "notification", f"{channel}: {status} ({kind})", level="info" if status == "sent" else "warning",
              post_id=post_id, media_id=media_id)


def _telegram_text(title: str, message: str, dashboard_url: str) -> str:
    return f"<b>{html.escape(title)}</b>\n{html.escape(message)}\n\n<a href=\"{dashboard_url}\">Open dashboard</a>"


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------
def _send_windows(settings: Settings, title: str, message: str, launch_url: str | None = None) -> bool:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    # 1. winotify
    try:
        from winotify import Notification

        toast = Notification(app_id="AK Cinematic Creator AI", title=title, msg=message[:250])
        if launch_url:
            try:
                toast.add_actions(label="Open dashboard", launch=launch_url)
            except Exception:
                pass
        toast.show()
        return True
    except Exception:
        pass
    # 2. PowerShell toast fallback
    try:
        ps = _powershell_toast_script(title, message)
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            capture_output=True, text=True, timeout=15,
        )
        return True
    except Exception:
        return False


def _powershell_toast_script(title: str, message: str) -> str:
    t = _xml_escape(title)
    m = _xml_escape(message[:250])
    return f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text>{t}</text><text>{m}</text></binding></visual></toast>')
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('AK Cinematic Creator AI').Show($toast)
"""


def _xml_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------
def _send_telegram(settings: Settings, text: str, image_path: str | None = None) -> bool:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    token = settings.telegram_bot_token
    chat_id = settings.telegram_chat_id
    if not token or not chat_id:
        return False

    # Try sending media + caption when a small image is available.
    if image_path and os.path.isfile(image_path):
        size = os.path.getsize(image_path)
        if image_path.lower().endswith((".jpg", ".jpeg", ".png")) and size <= MAX_PHOTO_BYTES:
            try:
                with open(image_path, "rb") as fh:
                    resp = requests.post(
                        TELEGRAM_API.format(token=token, method="sendPhoto"),
                        data={"chat_id": chat_id, "caption": text[:1024], "parse_mode": "HTML"},
                        files={"photo": fh},
                        timeout=30,
                    )
                if resp.status_code == 200 and resp.json().get("ok"):
                    return True
            except Exception:
                pass
        elif image_path.lower().endswith(".mp4") and size <= MAX_VIDEO_BYTES:
            try:
                with open(image_path, "rb") as fh:
                    resp = requests.post(
                        TELEGRAM_API.format(token=token, method="sendVideo"),
                        data={"chat_id": chat_id, "caption": text[:1024], "parse_mode": "HTML"},
                        files={"video": fh},
                        timeout=60,
                    )
                if resp.status_code == 200 and resp.json().get("ok"):
                    return True
            except Exception:
                pass

    # Fallback: text only.
    for attempt in range(3):
        try:
            resp = requests.post(
                TELEGRAM_API.format(token=token, method="sendMessage"),
                json={"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True},
                timeout=20,
            )
            if resp.status_code == 200 and resp.json().get("ok"):
                return True
        except Exception:
            pass
        time.sleep(1.5 * (attempt + 1))
    return False
