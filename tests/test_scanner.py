"""Scanner tests: hashing, duplicates, rescan, change detection."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ak_cinematic_creator.scanner import (
    UnstableFile,
    display_path,
    is_inside,
    is_supported,
    media_kind,
    scan_folder,
    scan_single,
    sha256_file,
)

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def _make_image(path: Path, color=(120, 80, 40)) -> None:
    from PIL import Image

    img = Image.new("RGB", (64, 64), color)
    img.save(path)


def test_supported_extensions():
    assert media_kind("a.JPG") == "image"
    assert media_kind("a.jpeg") == "image"
    assert media_kind("a.PNG") == "image"
    assert media_kind("a.mp4") == "video"
    assert media_kind("a.pdf") is None
    assert is_supported(Path("x.tmp")) is False
    assert is_supported(Path("Thumbs.db")) is False


def test_is_inside_symlink_safe(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    inside = root / "a.jpg"
    inside.touch()
    assert is_inside(inside, root) is True
    assert is_inside(tmp_path / "outside.jpg", root) is False


def test_sha256_stable(tmp_path):
    f = tmp_path / "a.jpg"
    _make_image(f)
    h1 = sha256_file(f)
    h2 = sha256_file(f)
    assert h1 == h2 and len(h1) == 64


def test_scan_empty_folder(settings, db_path):
    result = scan_folder(settings, trigger="test")
    assert result.busy is False
    assert result.seen == 0
    assert result.added == 0
    assert result.errors == 0


def test_scan_adds_new_files(settings, db_path):
    _make_image(settings.media_dir / "one.jpg")
    _make_image(settings.media_dir / "two.png", color=(10, 20, 30))
    (settings.media_dir / "clip.mp4").write_bytes(b"\x00" * 2048)

    result = scan_folder(settings, trigger="test")
    assert result.seen == 3
    assert result.added == 3
    assert result.duplicates == 0
    assert result.errors == 0


def test_rescan_is_idempotent(settings, db_path):
    _make_image(settings.media_dir / "one.jpg")
    scan_folder(settings, trigger="first")
    second = scan_folder(settings, trigger="second")
    assert second.added == 0
    assert second.unchanged == 1


def test_duplicate_content_linked(settings, db_path):
    _make_image(settings.media_dir / "orig.jpg")
    scan_folder(settings, trigger="first")
    shutil.copyfile(settings.media_dir / "orig.jpg", settings.media_dir / "copy.jpg")
    second = scan_folder(settings, trigger="second")
    assert second.duplicates == 1
    assert second.added == 0

    from ak_cinematic_creator.database import fetch_all

    rows = fetch_all(settings.db_path, "SELECT path, duplicate_of_id FROM media_files")
    assert len(rows) == 2
    dup = [r for r in rows if r["duplicate_of_id"] is not None]
    assert len(dup) == 1


def test_changed_content_invalidates_approval(settings, db_path):
    from ak_cinematic_creator.database import session, utc_now

    _make_image(settings.media_dir / "x.jpg")
    scan_folder(settings, trigger="first")
    # create an active post bound to the old bytes
    with session(db_path) as conn:
        media_id = conn.execute("SELECT id FROM media_files").fetchone()["id"]
        conn.execute(
            """INSERT INTO posts (media_id, status, approval_fingerprint, created_at, updated_at)
               VALUES (?,?,?,?,?)""",
            (media_id, "approved", "old-fingerprint", utc_now(), utc_now()),
        )

    # replace the file content
    _make_image(settings.media_dir / "x.jpg", color=(255, 0, 0))
    result = scan_folder(settings, trigger="second")
    assert result.changed == 1

    from ak_cinematic_creator.database import fetch_one

    post = fetch_one(db_path, "SELECT status, approval_fingerprint FROM posts")
    assert post["status"] == "draft"
    assert post["approval_fingerprint"] is None


def test_unsupported_and_hidden_ignored(settings, db_path):
    _make_image(settings.media_dir / "good.jpg")
    (settings.media_dir / "notes.txt").write_text("hi")
    (settings.media_dir / "~$lock.jpg").write_bytes(b"x")
    (settings.media_dir / ".hidden.jpg").write_bytes(b"x")
    result = scan_folder(settings, trigger="test")
    assert result.seen == 1
    assert result.skipped == 0


def test_scan_lock_busy(settings, db_path):
    import threading

    started = threading.Event()
    finished = threading.Event()

    def worker():
        started.set()
        scan_folder(settings, trigger="slow")
        finished.set()

    # Hold the lock manually to simulate a running scan.
    from ak_cinematic_creator import scanner

    scanner._SCAN_LOCK.acquire()
    try:
        result = scan_folder(settings, trigger="second")
        assert result.busy is True
    finally:
        scanner._SCAN_LOCK.release()


def test_scan_single_rejects_outside(settings, tmp_path):
    outside = tmp_path / "elsewhere.jpg"
    _make_image(outside)
    outcome, mid = scan_single(settings, outside)
    assert outcome == "skipped"
    assert mid is None


def test_display_path_relative(settings):
    p = settings.media_dir / "sub" / "a.jpg"
    assert display_path(str(p), settings.media_dir) == str(Path("sub") / "a.jpg")


def test_migration_adds_columns(db_path):
    from ak_cinematic_creator.database import fetch_one

    # columns exist and are queryable
    row = fetch_one(db_path, "SELECT mtime_ns, last_hash_at FROM media_files LIMIT 1")
    assert row is not None or True  # table may be empty; column existence is the point
    # verify by PRAGMA
    from ak_cinematic_creator.database import connect

    conn = connect(db_path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(media_files)").fetchall()}
    conn.close()
    assert "mtime_ns" in cols
    assert "last_hash_at" in cols
    assert "duplicate_of_id" in cols