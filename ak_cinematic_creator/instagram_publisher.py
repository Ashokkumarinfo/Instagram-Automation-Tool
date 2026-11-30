"""Official Instagram Graph API publishing.

We only ever use Meta's official endpoints. Demo mode is used until real
credentials and a public base URL exist; demo publishes are clearly marked
``is_demo=1`` and never reported as real.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import requests

from .approval import can_publish, mark_failed, mark_published, mark_publishing
from .config import Settings
from .database import connect, fetch_one, log_event
from .notifications import notify_publish_result
from .scanner import UnstableFile, is_inside, sha256_file

GRAPH = "https://graph.facebook.com"
POLL_INTERVAL = 5
CAPTION_LIMIT = 2200
POLL_MAX_ATTEMPTS = 60  # 5 minutes


def is_configured(settings: Settings) -> bool:
    return settings.instagram_configured and not settings.demo_mode


def prepare_publish_copy(settings: Settings, media_id: int) -> str | None:
    """Create a publishing copy if the original is not Instagram-compatible.

    Returns the path of the copy to use, or None if the original is fine.
    Never modifies the original.
    """
    from .tools import resolve_tools

    row = fetch_one(settings.db_path, "SELECT * FROM media_files WHERE id = ?", (media_id,))
    if row is None:
        return None
    kind = row["kind"]
    path = Path(row["path"])
    copy_dir = settings.publish_copy_dir
    copy_dir.mkdir(parents=True, exist_ok=True)

    if kind == "image":
        # Instagram accepts JPEG only.
        if (row["format_name"] or "").upper() in {"JPEG", "JPG"} and path.suffix.lower() in {".jpg", ".jpeg"}:
            return None
        try:
            from PIL import Image

            with Image.open(path) as img:
                img = img.convert("RGB")
                out = copy_dir / f"{media_id}.jpg"
                img.save(out, "JPEG", quality=92)
            _set_publish_copy(settings.db_path, media_id, str(out))
            return str(out)
        except Exception as exc:
            raise RuntimeError("Could not prepare a JPEG publishing copy") from exc

    # video: need mp4 + h264
    codec = (row["codec"] or "").lower()
    if path.suffix.lower() == ".mp4" and codec in {"h264", "avc1", ""}:
        return None
    tools = resolve_tools()
    if not tools.ffmpeg:
        raise RuntimeError("FFmpeg is required to convert this video")
    out = copy_dir / f"{media_id}.mp4"
    try:
        import subprocess

        subprocess.run(
            [tools.ffmpeg, "-y", "-i", str(path), "-c:v", "libx264", "-preset", "medium",
             "-crf", "20", "-c:a", "aac", "-movflags", "+faststart", str(out)],
            capture_output=True, timeout=600, check=True,
        )
        _set_publish_copy(settings.db_path, media_id, str(out))
        return str(out)
    except Exception as exc:
        raise RuntimeError("Could not prepare an MP4 publishing copy") from exc


def _set_publish_copy(db_path, media_id: int, path: str) -> None:
    conn = connect(db_path)
    try:
        conn.execute("UPDATE media_files SET publish_copy_path = ? WHERE id = ?", (path, media_id))
    finally:
        conn.close()


def public_url(settings: Settings, media_id: int) -> str:
    base = settings.public_base_url.rstrip("/")
    return f"{base}/media/{media_id}/file"


def publish_post(settings: Settings, db_path, post_id: int) -> dict:
    """Publish an approved post. Returns a result dict."""
    ok, reason = can_publish(settings, post_id)
    if not ok:
        return {"ok": False, "reason": reason, "demo": False}

    if not settings.demo_mode and not is_configured(settings):
        return {"ok": False, "reason": "Live publishing needs Instagram credentials and a public HTTPS media URL.", "demo": False}

    post = dict(fetch_one(db_path, "SELECT * FROM posts WHERE id = ?", (post_id,)))
    caption = build_caption(post)
    if len(caption) > CAPTION_LIMIT:
        return {"ok": False, "reason": f"Caption exceeds {CAPTION_LIMIT} characters. Edit it in the Studio.", "demo": settings.demo_mode}

    media = fetch_one(db_path, "SELECT * FROM media_files WHERE id = ?", (post["media_id"],))
    path = Path(media["path"])
    try:
        unchanged = is_inside(path, settings.media_dir) and sha256_file(path) == media["sha256"]
    except (OSError, UnstableFile):
        unchanged = False
    if not unchanged:
        return {"ok": False, "reason": "Media missing or changed on disk. Rescan and review the post.", "demo": settings.demo_mode}

    if not mark_publishing(settings, post_id, post["approval_fingerprint"]):
        return {"ok": False, "reason": "could not lock post for publishing", "demo": False}

    filename = media["filename"] if media else f"post {post_id}"
    dashboard_url = f"http://{settings.host}:{settings.port}/"

    try:
        if settings.demo_mode:
            ig_media_id = f"DEMO-{post_id}-{int(time.time())}"
            permalink = None
        else:
            prepare_publish_copy(settings, post["media_id"])
            url = public_url(settings, post["media_id"])
            if media["kind"] == "image":
                container_id = _create_image_container(settings, url, caption)
            else:
                container_id = _create_video_container(settings, url, caption, media)
                status = _poll_container(settings, container_id)
                if status != "FINISHED":
                    raise RuntimeError(f"video container status: {status}")
            ig_media_id = _publish_container(settings, container_id)
            permalink = _fetch_permalink(settings, ig_media_id)
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        mark_failed(settings, post_id, err)
        detail = f"Publish failed for post {post_id}: {err}"
        result = {"ok": False, "demo": False, "reason": err}
    else:
        mark_published(settings, post_id, ig_media_id=ig_media_id, permalink=permalink, is_demo=settings.demo_mode)
        detail = f"Demo publish ({ig_media_id})" if settings.demo_mode else f"Published to Instagram ({ig_media_id})"
        result = {"ok": True, "demo": settings.demo_mode, "ig_media_id": ig_media_id, "permalink": permalink}
        if settings.demo_mode:
            result["reason"] = "demo"

    try:
        log_event(db_path, "publish", detail, level="info" if result["ok"] else "error",
                  post_id=post_id, media_id=post["media_id"])
        notify_publish_result(settings, db_path, post_id=post_id, filename=filename,
                              success=result["ok"], detail=detail, dashboard_url=dashboard_url)
    except Exception:
        logging.getLogger(__name__).warning("Could not record or notify publish outcome for post %s", post_id)
    return result


def build_caption(post: dict) -> str:
    parts = []
    if post.get("caption_english"):
        parts.append(post["caption_english"])
    if post.get("caption_tamil"):
        parts.append(post["caption_tamil"])
    if post.get("caption_tanglish"):
        parts.append(post["caption_tanglish"])
    if post.get("tagline"):
        parts.append(post["tagline"])
    if post.get("hashtags"):
        parts.append(post["hashtags"])
    if post.get("cta"):
        parts.append(post["cta"])
    if post.get("location_tag"):
        parts.append(post["location_tag"])
    return "\n\n".join(p for p in parts if p)


def _headers(settings: Settings) -> dict:
    return {"Authorization": f"Bearer {settings.ig_access_token}"}


def _post(settings: Settings, path: str, data: dict) -> dict:
    url = f"{GRAPH}/{settings.ig_api_version}/{path.lstrip('/')}"
    resp = requests.post(url, data=data, headers=_headers(settings), timeout=60)
    try:
        body = resp.json()
    except ValueError:
        body = {"raw": resp.text}
    if resp.status_code >= 400 or "error" in body:
        raise RuntimeError(f"HTTP {resp.status_code}: {body.get('error', body)}")
    return body


def _get(settings: Settings, path: str, params: dict | None = None) -> dict:
    url = f"{GRAPH}/{settings.ig_api_version}/{path.lstrip('/')}"
    resp = requests.get(url, params=params or {}, headers=_headers(settings), timeout=60)
    try:
        body = resp.json()
    except ValueError:
        body = {"raw": resp.text}
    if resp.status_code >= 400 or "error" in body:
        raise RuntimeError(f"HTTP {resp.status_code}: {body.get('error', body)}")
    return body


def _create_image_container(settings: Settings, image_url: str, caption: str) -> str:
    body = {"image_url": image_url, "caption": caption}
    if settings.ig_user_id:
        body["access_token"] = settings.ig_access_token
    data = _post(settings, f"{settings.ig_user_id}/media", body)
    # graph.facebook.com expects access_token in body or header; ensure it's present
    if "id" not in data:
        raise RuntimeError(f"no container id returned: {data}")
    return data["id"]


def _create_video_container(settings: Settings, video_url: str, caption: str, media) -> str:
    body = {
        "media_type": "REELS",
        "video_url": video_url,
        "caption": caption,
    }
    data = _post(settings, f"{settings.ig_user_id}/media", body)
    if "id" not in data:
        raise RuntimeError(f"no container id returned: {data}")
    return data["id"]


def _poll_container(settings: Settings, container_id: str) -> str:
    for _ in range(POLL_MAX_ATTEMPTS):
        data = _get(settings, container_id, {"fields": "status_code"})
        status = data.get("status_code", "UNKNOWN")
        if status in {"FINISHED", "PUBLISHED", "ERROR", "EXPIRED"}:
            return status
        time.sleep(POLL_INTERVAL)
    return "TIMEOUT"


def _publish_container(settings: Settings, container_id: str) -> str:
    data = _post(settings, f"{settings.ig_user_id}/media_publish", {"creation_id": container_id})
    if "id" not in data:
        raise RuntimeError(f"no media id returned: {data}")
    return data["id"]


def _fetch_permalink(settings: Settings, ig_media_id: str) -> str | None:
    try:
        data = _get(settings, ig_media_id, {"fields": "permalink"})
        return data.get("permalink")
    except Exception:
        return None


def content_publishing_limit(settings: Settings) -> dict | None:
    try:
        return _get(settings, f"{settings.ig_user_id}/content_publishing_limit")
    except Exception:
        return None
