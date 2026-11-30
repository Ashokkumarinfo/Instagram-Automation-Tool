"""Media quality inspection for images and videos.

Nothing here alters the original file. Thumbnails/posters are written to
``data/cache/thumbs/`` only. We never upscale; low-resolution media is
reported as low-resolution, not "enhanced".
"""

from __future__ import annotations

import json
import math
import os
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from .config import Settings, ensure_runtime_dirs
from .database import connect, json_dumps, log_event, utc_now
from .tools import resolve_tools

THUMB_MAX = 320
IMAGE_WARN_MIN_SIDE = 720
IMAGE_FAIL_MIN_SIDE = 320
VIDEO_WARN_MIN_SIDE = 720
VIDEO_FAIL_MIN_SIDE = 320
SHARPNESS_OK = 120.0
SHARPNESS_WARN = 40.0
IMAGE_MAX_BYTES = 8 * 1024 * 1024
VIDEO_MAX_BYTES = 100 * 1024 * 1024


@dataclass(slots=True)
class QualityIssue:
    level: str  # "fail" | "warn" | "info"
    code: str
    message: str


@dataclass(slots=True)
class AnalysisResult:
    media_id: int
    kind: str
    width: int | None = None
    height: int | None = None
    aspect_ratio: str | None = None
    format_name: str | None = None
    duration_seconds: float | None = None
    fps: float | None = None
    codec: str | None = None
    bitrate: int | None = None
    has_audio: bool | None = None
    file_size: int = 0
    sharpness: float | None = None
    issues: list[QualityIssue] = field(default_factory=list)
    score: int = 100
    thumb_path: str | None = None
    compatibility: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def status(self) -> str:
        if any(i.level == "fail" for i in self.issues):
            return "fail"
        if any(i.level == "warn" for i in self.issues):
            return "warn"
        return "ok"

    def issues_as_dicts(self) -> list[dict]:
        return [{"level": i.level, "code": i.code, "message": i.message} for i in self.issues]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def analyze_media(settings: Settings, media_id: int) -> AnalysisResult | None:
    """Inspect one media item, persist results, return the report."""
    ensure_runtime_dirs(settings)
    conn = connect(settings.db_path)
    try:
        row = conn.execute("SELECT * FROM media_files WHERE id = ?", (media_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None

    path = Path(row["path"])
    if not path.is_file():
        _persist_failure(settings, media_id, "File no longer exists on disk")
        return None

    if row["kind"] == "image":
        result = _analyze_image(settings, media_id, path, row)
    else:
        result = _analyze_video(settings, media_id, path, row)

    _apply_score(result)
    _persist(settings, result)
    return result


def analyze_pending(settings: Settings, limit: int = 50) -> list[AnalysisResult]:
    """Analyze every media item that has not been analyzed yet."""
    conn = connect(settings.db_path)
    try:
        rows = conn.execute(
            "SELECT id FROM media_files WHERE state IN ('detected','error') AND duplicate_of_id IS NULL ORDER BY id LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    out: list[AnalysisResult] = []
    for row in rows:
        res = analyze_media(settings, int(row["id"]))
        if res is not None:
            out.append(res)
    return out


def get_analysis(settings: Settings, media_id: int) -> AnalysisResult | None:
    """Reconstruct an AnalysisResult from the stored row (no re-probe)."""
    conn = connect(settings.db_path)
    try:
        row = conn.execute("SELECT * FROM media_files WHERE id = ?", (media_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    result = AnalysisResult(
        media_id=media_id,
        kind=row["kind"],
        width=row["width"],
        height=row["height"],
        aspect_ratio=row["aspect_ratio"],
        format_name=row["format_name"],
        duration_seconds=row["duration_seconds"],
        fps=row["fps"],
        codec=row["codec"],
        bitrate=row["bitrate"],
        has_audio=bool(row["has_audio"]) if row["has_audio"] is not None else None,
        file_size=row["size_bytes"],
        thumb_path=row["thumb_path"],
    )
    result.issues = [
        QualityIssue(i["level"], i["code"], i["message"])
        for i in _safe_json(row["issues_json"], [])
    ]
    result.raw = _safe_json(row["analysis_json"], {})
    result.score = row["quality_score"] if row["quality_score"] is not None else _score_from_issues(result.issues)
    return result


# ---------------------------------------------------------------------------
# Image analysis
# ---------------------------------------------------------------------------
def _analyze_image(settings: Settings, media_id: int, path: Path, row) -> AnalysisResult:
    result = AnalysisResult(media_id=media_id, kind="image", file_size=path.stat().st_size)
    try:
        with Image.open(path) as raw:
            raw.verify()
    except Exception as exc:
        result.issues.append(QualityIssue("fail", "corrupt", f"Image failed integrity check: {type(exc).__name__}"))
        return result

    try:
        with Image.open(path) as raw:
            img = ImageOps.exif_transpose(raw)
            img.load()
            result.width = img.width
            result.height = img.height
            result.format_name = (img.format or path.suffix.lstrip(".")).upper()
            result.aspect_ratio = _aspect_ratio(img.width, img.height)
            result.sharpness = _sharpness(img)
            result.raw = {"mode": img.mode, "exif": bool(img.getexif())}
            thumb = _make_image_thumbnail(settings, media_id, img)
            result.thumb_path = thumb
    except Exception as exc:
        result.issues.append(QualityIssue("fail", "read_error", f"Could not read image: {type(exc).__name__}"))
        return result

    # checks
    min_side = min(result.width or 0, result.height or 0)
    if min_side < IMAGE_FAIL_MIN_SIDE:
        result.issues.append(QualityIssue("fail", "too_small", f"Resolution too low ({result.width}×{result.height}); minimum {IMAGE_FAIL_MIN_SIDE}px"))
    elif min_side < IMAGE_WARN_MIN_SIDE:
        result.issues.append(QualityIssue("warn", "low_res", f"Below recommended {IMAGE_WARN_MIN_SIDE}px on the short side ({result.width}×{result.height})"))

    if result.sharpness is not None:
        if result.sharpness < SHARPNESS_WARN:
            result.issues.append(QualityIssue("fail", "blurry", "Image appears very blurry or out of focus"))
        elif result.sharpness < SHARPNESS_OK:
            result.issues.append(QualityIssue("warn", "soft", "Image is a little soft; check focus"))

    if result.file_size > IMAGE_MAX_BYTES:
        result.issues.append(QualityIssue("warn", "large_file", f"File is {result.file_size // (1024*1024)} MB; Instagram image limit is 8 MB"))

    ratio = _ratio_value(result.width or 1, result.height or 1)
    if ratio > 1.91 or ratio < 0.8:  # outside IG feed range (1.91:1 .. 4:5)
        result.issues.append(QualityIssue("info", "aspect", f"Aspect ratio {result.aspect_ratio} is outside the standard feed range (1.91:1 to 4:5); may be cropped by Instagram"))
    if result.aspect_ratio in {"9:16", "16:9"}:
        result.compatibility.append("Suitable for Reels/Stories" if result.aspect_ratio == "9:16" else "Suitable for landscape posts")

    if not result.issues:
        result.compatibility.append("No quality problems detected")
    return result


def _make_image_thumbnail(settings: Settings, media_id: int, img: Image.Image) -> str | None:
    try:
        settings.thumb_dir.mkdir(parents=True, exist_ok=True)
        thumb = img.copy()
        thumb.thumbnail((THUMB_MAX, THUMB_MAX), Image.LANCZOS)
        if thumb.mode not in ("RGB", "L"):
            thumb = thumb.convert("RGB")
        elif thumb.mode == "L":
            thumb = thumb.convert("RGB")
        out = settings.thumb_dir / f"{media_id}.jpg"
        thumb.save(out, "JPEG", quality=85, optimize=True)
        return str(out)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Video analysis
# ---------------------------------------------------------------------------
def _analyze_video(settings: Settings, media_id: int, path: Path, row) -> AnalysisResult:
    result = AnalysisResult(media_id=media_id, kind="video", file_size=path.stat().st_size)
    tools = resolve_tools()
    if not tools.ffprobe:
        result.issues.append(QualityIssue("fail", "no_ffprobe", "ffprobe is not installed; cannot inspect video"))
        return result

    # Probe
    try:
        proc = subprocess.run(
            [tools.ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True,
            text=True,
            timeout=90,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        result.issues.append(QualityIssue("fail", "probe_timeout", "ffprobe timed out"))
        return result
    except OSError as exc:
        result.issues.append(QualityIssue("fail", "probe_error", f"ffprobe failed: {exc}"))
        return result

    if proc.returncode != 0:
        result.issues.append(QualityIssue("fail", "probe_failed", "ffprobe could not read the file"))
        return result

    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        result.issues.append(QualityIssue("fail", "probe_parse", "ffprobe output was not valid JSON"))
        return result

    streams = data.get("streams") or []
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}

    if video_stream is None:
        result.issues.append(QualityIssue("fail", "no_video", "File has no video stream"))
        return result

    result.width = _int(video_stream.get("width"))
    result.height = _int(video_stream.get("height"))
    result.codec = video_stream.get("codec_name")
    result.format_name = (video_stream.get("codec_name") or "").upper()
    result.aspect_ratio = _aspect_ratio(result.width or 1, result.height or 1)
    result.fps = _parse_fps(video_stream.get("r_frame_rate") or video_stream.get("avg_frame_rate"))
    result.duration_seconds = _float(video_stream.get("duration") or fmt.get("duration"))
    result.bitrate = _int(fmt.get("bit_rate") or video_stream.get("bit_rate"))
    result.has_audio = audio_stream is not None
    result.raw = {"format": fmt.get("format_name"), "streams": len(streams)}

    # Checks
    min_side = min(result.width or 0, result.height or 0)
    if min_side < VIDEO_FAIL_MIN_SIDE:
        result.issues.append(QualityIssue("fail", "too_small", f"Resolution too low ({result.width}×{result.height})"))
    elif min_side < VIDEO_WARN_MIN_SIDE:
        result.issues.append(QualityIssue("warn", "low_res", f"Below recommended {VIDEO_WARN_MIN_SIDE}px on the short side"))

    if result.fps is not None:
        if result.fps < 24:
            result.issues.append(QualityIssue("warn", "low_fps", f"Low frame rate ({result.fps:.1f} fps)"))
        elif result.fps > 60:
            result.issues.append(QualityIssue("info", "high_fps", f"High frame rate ({result.fps:.1f} fps)"))

    if result.duration_seconds is not None:
        if result.duration_seconds > 90:
            result.issues.append(QualityIssue("warn", "long", f"Duration {result.duration_seconds:.1f}s exceeds the 90s Reels limit"))
        elif result.duration_seconds < 3:
            result.issues.append(QualityIssue("info", "very_short", "Very short clip"))

    if result.codec and result.codec not in {"h264", "hevc", "h265", "vp9", "av1"}:
        result.issues.append(QualityIssue("warn", "codec", f"Codec {result.codec} may not be Instagram-compatible (prefer H.264)"))

    if not result.has_audio:
        result.issues.append(QualityIssue("info", "no_audio", "No audio track (silent video)"))

    if result.file_size > VIDEO_MAX_BYTES:
        result.issues.append(QualityIssue("warn", "large_file", f"File is {result.file_size // (1024*1024)} MB"))

    # Integrity check via ffmpeg
    if tools.ffmpeg:
        integrity_errors = _ffmpeg_integrity(tools.ffmpeg, path)
        if integrity_errors:
            result.issues.append(QualityIssue("fail", "integrity", "Video failed integrity check: " + integrity_errors[:200]))

    # poster
    result.thumb_path = _make_video_poster(settings, media_id, tools.ffmpeg, path, result.duration_seconds)

    if result.codec == "h264":
        result.compatibility.append("H.264 video - Instagram compatible")
    if result.aspect_ratio == "9:16":
        result.compatibility.append("9:16 - suitable for Reels/Stories")
    if not result.issues:
        result.compatibility.append("No quality problems detected")
    return result


def _make_video_poster(settings: Settings, media_id: int, ffmpeg: str | None, path: Path, duration: float | None) -> str | None:
    if not ffmpeg:
        return None
    out = settings.thumb_dir / f"{media_id}.jpg"
    settings.thumb_dir.mkdir(parents=True, exist_ok=True)
    # Try 1s in, then 0s.
    for ss in ("1", "0"):
        try:
            proc = subprocess.run(
                [ffmpeg, "-y", "-ss", ss, "-i", str(path), "-frames:v", "1",
                 "-vf", f"scale={THUMB_MAX}:-1", str(out)],
                capture_output=True,
                text=True,
                timeout=60,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                return str(out)
        except (subprocess.TimeoutExpired, OSError):
            continue
    return None


def _ffmpeg_integrity(ffmpeg: str, path: Path) -> str:
    try:
        proc = subprocess.run(
            [ffmpeg, "-v", "error", "-i", str(path), "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=180,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return "integrity check timed out"
    except OSError as exc:
        return str(exc)
    err = (proc.stderr or "").strip()
    # Filter out benign lines.
    lines = [ln for ln in err.splitlines() if ln.strip()]
    return " | ".join(lines[:3])


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------
def _persist(settings: Settings, result: AnalysisResult) -> None:
    conn = connect(settings.db_path)
    try:
        now = utc_now()
        conn.execute(
            """UPDATE media_files
               SET width = ?, height = ?, aspect_ratio = ?, duration_seconds = ?,
                   fps = ?, codec = ?, bitrate = ?, has_audio = ?,
                   format_name = ?, quality_status = ?, quality_score = ?,
                   issues_json = ?, analysis_json = ?, thumb_path = ?,
                   analyzed_at = ?, state = CASE WHEN state IN ('detected','error') THEN 'analyzed' ELSE state END,
                   last_seen_at = ?
               WHERE id = ?""",
            (
                result.width,
                result.height,
                result.aspect_ratio,
                result.duration_seconds,
                result.fps,
                result.codec,
                result.bitrate,
                None if result.has_audio is None else int(result.has_audio),
                result.format_name,
                result.status,
                result.score,
                json_dumps(result.issues_as_dicts()),
                json_dumps(result.raw),
                result.thumb_path,
                now,
                now,
                result.media_id,
            ),
        )
        log_event(
            settings.db_path,
            "analysis",
            f"Analyzed {result.kind}: score {result.score}/100 ({result.status})",
            media_id=result.media_id,
            meta={"issues": len(result.issues)},
        )
        try:
            from .notifications import notify_analysis_complete
            if os.environ.get("PYTEST_CURRENT_TEST"):
                raise RuntimeError("skip in tests")

            # fetch filename
            conn2 = connect(settings.db_path)
            try:
                r = conn2.execute("SELECT filename FROM media_files WHERE id = ?", (result.media_id,)).fetchone()
                fname = r["filename"] if r else f"media #{result.media_id}"
            finally:
                conn2.close()
            notify_analysis_complete(
                settings, settings.db_path, media_id=result.media_id, filename=fname,
                score=result.score, status=result.status,
                dashboard_url=f"http://{settings.host}:{settings.port}/",
            )
        except Exception:
            pass
    finally:
        conn.close()


def _persist_failure(settings: Settings, media_id: int, message: str) -> None:
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE media_files SET quality_status='fail', issues_json=?, analyzed_at=?, state='error' WHERE id=?",
            (json_dumps([{"level": "fail", "code": "missing", "message": message}]), utc_now(), media_id),
        )
    finally:
        conn.close()


def _apply_score(result: AnalysisResult) -> None:
    score = 100
    for issue in result.issues:
        if issue.level == "fail":
            score -= 30
        elif issue.level == "warn":
            score -= 12
        elif issue.level == "info":
            score -= 2
    result.score = max(0, min(100, score))


def _score_from_issues(issues: list[QualityIssue]) -> int:
    score = 100
    for issue in issues:
        score -= 30 if issue.level == "fail" else (12 if issue.level == "warn" else 2)
    return max(0, min(100, score))


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------
def _aspect_ratio(w: int, h: int) -> str:
    if w <= 0 or h <= 0:
        return ""
    from math import gcd

    g = gcd(w, h)
    return f"{w // g}:{h // g}"


def _ratio_value(w: int, h: int) -> float:
    if h == 0:
        return 0.0
    return w / h


def _sharpness(img: Image.Image) -> float:
    gray = ImageOps.grayscale(img)
    # Downscale for speed.
    max_side = 384
    if max(gray.size) > max_side:
        scale = max_side / max(gray.size)
        gray = gray.resize((max(8, int(gray.width * scale)), max(8, int(gray.height * scale))), Image.BILINEAR)
    w, h = gray.size
    px = list(gray.getdata())
    acc = 0.0
    n = 0
    for y in range(1, h - 1):
        base = y * w
        for x in range(1, w - 1):
            v = (
                -4 * px[base + x]
                + px[base - w + x]
                + px[base + w + x]
                + px[base + x - 1]
                + px[base + x + 1]
            )
            acc += v * v
            n += 1
    return acc / max(n, 1)


def _parse_fps(value) -> float | None:
    if not value:
        return None
    try:
        if "/" in str(value):
            num, den = str(value).split("/", 1)
            den = float(den)
            if den == 0:
                return None
            return float(num) / den
        return float(value)
    except (ValueError, ZeroDivisionError):
        return None


def _int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _safe_json(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default
