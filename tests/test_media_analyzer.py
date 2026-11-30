"""Media analyzer tests: images, corruption, thumbnails, videos."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ak_cinematic_creator.config import get_settings
from ak_cinematic_creator.media_analyzer import (
    analyze_media,
    analyze_pending,
    get_analysis,
)


def _make_image(path: Path, size=(128, 96), color=(120, 80, 40)) -> None:
    from PIL import Image

    img = Image.new("RGB", size, color)
    img.save(path)


def _make_textured_image(path: Path, size=(1024, 768)) -> None:
    """An image with edges so sharpness is high."""
    from PIL import Image

    img = Image.new("RGB", size, (40, 40, 40))
    px = img.load()
    for y in range(size[1]):
        for x in range(size[0]):
            if (x // 16 + y // 16) % 2 == 0:
                px[x, y] = (220, 200, 180)
    img.save(path)


@pytest.fixture()
def image_media(settings, db_path):
    from ak_cinematic_creator.scanner import scan_folder

    _make_textured_image(settings.media_dir / "photo.jpg")
    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one

    return int(fetch_one(settings.db_path, "SELECT id FROM media_files").id if False else fetch_one(settings.db_path, "SELECT id FROM media_files")["id"])


def test_analyze_good_image(settings, db_path, image_media):
    result = analyze_media(settings, image_media)
    assert result is not None
    assert result.status == "ok"
    assert result.width == 1024
    assert result.height == 768
    assert result.aspect_ratio == "4:3"
    assert result.score == 100
    assert result.thumb_path is not None
    assert Path(result.thumb_path).is_file()
    stored = get_analysis(settings, image_media)
    assert stored is not None
    assert stored.status == "ok"
    assert stored.score == 100


def test_analyze_tiny_image_fails(settings, db_path):
    _make_image(settings.media_dir / "tiny.jpg", size=(64, 64))
    from ak_cinematic_creator.scanner import scan_folder

    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one

    mid = int(fetch_one(settings.db_path, "SELECT id FROM media_files WHERE filename='tiny.jpg'")["id"])
    result = analyze_media(settings, mid)
    assert result.status == "fail"
    assert any(i.code == "too_small" for i in result.issues)


def test_analyze_corrupt_image(settings, db_path):
    bad = settings.media_dir / "broken.jpg"
    bad.write_bytes(b"not an image at all")
    # scanner skips unsupported? .jpg is supported; sha256 succeeds; row created
    from ak_cinematic_creator.scanner import scan_folder

    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one

    row = fetch_one(settings.db_path, "SELECT id FROM media_files WHERE filename='broken.jpg'")
    # scanner may have skipped (size>0 but hash ok) -> row exists
    if row is None:
        pytest.skip("scanner did not register the corrupt file")
    mid = int(row["id"])
    result = analyze_media(settings, mid)
    assert result is not None
    assert result.status == "fail"
    assert any(i.code in {"corrupt", "read_error"} for i in result.issues)


def test_analyze_pending(settings, db_path, image_media):
    # reset state to detected so analyze_pending picks it up
    from ak_cinematic_creator.database import connect

    conn = connect(settings.db_path)
    conn.execute("UPDATE media_files SET state='detected', analyzed_at=NULL WHERE id=?", (image_media,))
    conn.close()
    results = analyze_pending(settings)
    assert len(results) >= 1


def test_blurry_image_warns(settings, db_path):
    _make_image(settings.media_dir / "flat.jpg", size=(200, 150), color=(128, 128, 128))
    from ak_cinematic_creator.scanner import scan_folder

    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one

    mid = int(fetch_one(settings.db_path, "SELECT id FROM media_files WHERE filename='flat.jpg'")["id"])
    result = analyze_media(settings, mid)
    assert result is not None
    # uniform image has near-zero sharpness -> fail (blurry) or warn (soft)
    assert result.status in {"fail", "warn"}
    assert any(i.code in {"blurry", "soft"} for i in result.issues)


def test_thumbnail_dimensions(settings, db_path, image_media):
    from ak_cinematic_creator.database import fetch_one
    from ak_cinematic_creator.media_analyzer import analyze_media

    analyze_media(settings, image_media)
    row = fetch_one(settings.db_path, "SELECT thumb_path FROM media_files WHERE id=?", (image_media,))
    assert row["thumb_path"] is not None
    from PIL import Image

    with Image.open(row["thumb_path"]) as im:
        assert max(im.size) <= 320


# Video tests require ffmpeg
def _ffmpeg_available() -> bool:
    from ak_cinematic_creator.tools import resolve_tools

    return bool(resolve_tools().ffmpeg and resolve_tools().ffprobe)


def _make_video(path: Path) -> bool:
    tools = __import__("ak_cinematic_creator.tools", fromlist=["resolve_tools"]).resolve_tools()
    if not (tools.ffmpeg):
        return False
    try:
        subprocess.run(
            [
                tools.ffmpeg, "-y", "-f", "lavfi", "-i",
                "testsrc=duration=2:size=320x240:rate=30",
                "-f", "lavfi", "-i", "sine=frequency=1000:duration=2",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                str(path),
            ],
            capture_output=True,
            timeout=60,
        )
        return path.is_file() and path.stat().st_size > 0
    except Exception:
        return False


@pytest.mark.skipif(not _ffmpeg_available(), reason="ffmpeg not available")
def test_analyze_video(settings, db_path):
    video = settings.media_dir / "clip.mp4"
    if not _make_video(video):
        pytest.skip("could not generate test video")
    from ak_cinematic_creator.scanner import scan_folder

    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one

    mid = int(fetch_one(settings.db_path, "SELECT id FROM media_files WHERE filename='clip.mp4'")["id"])
    result = analyze_media(settings, mid)
    assert result is not None
    assert result.kind == "video"
    assert result.width == 320
    assert result.height == 240
    assert result.codec == "h264"
    assert result.has_audio is True
    assert result.duration_seconds is not None and result.duration_seconds > 1
    assert result.fps is not None
    assert result.thumb_path is not None
    assert Path(result.thumb_path).is_file()


@pytest.mark.skipif(not _ffmpeg_available(), reason="ffmpeg not available")
def test_video_integrity_fail(settings, db_path):
    # truncated file
    video = settings.media_dir / "broken.mp4"
    video.write_bytes(b"\x00" * 1024)
    from ak_cinematic_creator.scanner import scan_folder

    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one

    row = fetch_one(settings.db_path, "SELECT id FROM media_files WHERE filename='broken.mp4'")
    if row is None:
        pytest.skip("scanner skipped the file")
    result = analyze_media(settings, int(row["id"]))
    assert result is not None
    assert result.status == "fail"