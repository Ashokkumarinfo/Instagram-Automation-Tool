"""Instagram publisher tests (demo mode + publish-copy preparation)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from ak_cinematic_creator.approval import approve, request_approval
from ak_cinematic_creator.caption_engine import generate_options, store_options
from ak_cinematic_creator.instagram_publisher import (
    is_configured,
    prepare_publish_copy,
    publish_post,
)


def _setup_approved_post(settings, db_path):
    from PIL import Image

    Image.new("RGB", (640, 480), (100, 120, 140)).save(settings.media_dir / "p.jpg")
    from ak_cinematic_creator.scanner import scan_folder

    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one

    mid = int(fetch_one(db_path, "SELECT id FROM media_files")["id"])
    options, _ = generate_options(settings, mid)
    post_id = store_options(settings, mid, options)
    request_approval(settings, post_id)
    approve(settings, post_id)
    return mid, post_id


def test_is_configured_false_in_demo(settings):
    assert is_configured(settings) is False


def test_publish_demo(settings, db_path):
    _mid, post_id = _setup_approved_post(settings, db_path)
    result = publish_post(settings, db_path, post_id)
    assert result["ok"] is True
    assert result["demo"] is True
    assert str(result["ig_media_id"]).startswith("DEMO-")
    from ak_cinematic_creator.database import fetch_one

    row = fetch_one(db_path, "SELECT status, is_demo, ig_media_id FROM posts WHERE id=?", (post_id,))
    assert row["status"] == "published"
    assert row["is_demo"] == 1


def test_publish_blocks_unapproved(settings, db_path):
    from PIL import Image

    Image.new("RGB", (640, 480), (100, 120, 140)).save(settings.media_dir / "p.jpg")
    from ak_cinematic_creator.scanner import scan_folder

    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one

    mid = int(fetch_one(db_path, "SELECT id FROM media_files")["id"])
    from ak_cinematic_creator.caption_engine import generate_options, store_options

    options, _ = generate_options(settings, mid)
    post_id = store_options(settings, mid, options)
    result = publish_post(settings, db_path, post_id)
    assert result["ok"] is False


def test_live_publish_with_notification_failure(settings, db_path):
    from ak_cinematic_creator import instagram_publisher as publisher
    from ak_cinematic_creator.database import fetch_one

    mid, post_id = _setup_approved_post(settings, db_path)
    settings.demo_mode = False
    settings.ig_user_id = "test-user"
    settings.ig_access_token = "test-token"
    settings.public_base_url = "https://media.example"
    post = dict(fetch_one(db_path, "SELECT * FROM posts WHERE id=?", (post_id,)))
    with patch.object(publisher, "_post", side_effect=[{"id": "container"}, {"id": "published-id"}]) as graph, \
         patch.object(publisher, "_get", return_value={"permalink": "example"}), \
         patch.object(publisher, "notify_publish_result", side_effect=RuntimeError("offline")):
        result = publish_post(settings, db_path, post_id)
    assert graph.call_args_list[0].args[2]["caption"] == publisher.build_caption(post)
    assert graph.call_args_list[0].args[2]["image_url"].endswith(f"/media/{mid}/file")
    assert result["ok"] and not result["demo"]
    assert fetch_one(db_path, "SELECT status FROM posts WHERE id=?", (post_id,))["status"] == "published"


def test_incomplete_live_configuration_preserves_approval(settings, db_path):
    from ak_cinematic_creator.database import fetch_one

    _, post_id = _setup_approved_post(settings, db_path)
    settings.demo_mode = False
    result = publish_post(settings, db_path, post_id)
    assert not result["ok"] and not result["demo"]
    assert fetch_one(db_path, "SELECT status FROM posts WHERE id=?", (post_id,))["status"] == "approved"


def test_long_caption_blocked_before_publish(settings, db_path):
    from ak_cinematic_creator.database import session

    _, post_id = _setup_approved_post(settings, db_path)
    with session(db_path) as conn:
        conn.execute("UPDATE posts SET status='draft', caption_english=? WHERE id=?", ("a" * 2201, post_id))
    assert approve(settings, post_id)[0]
    assert "2200" in publish_post(settings, db_path, post_id)["reason"]


def test_publish_blocks_unscanned_replacement(settings, db_path):
    _, post_id = _setup_approved_post(settings, db_path)
    (settings.media_dir / "p.jpg").write_bytes(b"replacement")
    result = publish_post(settings, db_path, post_id)
    assert not result["ok"] and "Rescan" in result["reason"]


def test_prepare_publish_copy_converts_png(settings, db_path):
    from PIL import Image

    Image.new("RGB", (640, 480), (100, 120, 140)).save(settings.media_dir / "p.png")
    from ak_cinematic_creator.scanner import scan_folder

    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one

    mid = int(fetch_one(db_path, "SELECT id FROM media_files")["id"])
    # force format_name to PNG by re-reading? scanner sets kind only; format_name is None until analyzed
    # prepare_publish_copy checks format_name; set it manually
    from ak_cinematic_creator.database import connect

    conn = connect(db_path)
    conn.execute("UPDATE media_files SET format_name='PNG' WHERE id=?", (mid,))
    conn.close()
    copy = prepare_publish_copy(settings, mid)
    assert copy is not None
    assert Path(copy).is_file()
    assert Path(copy).suffix == ".jpg"


def test_prepare_publish_copy_skips_jpeg(settings, db_path):
    from PIL import Image

    Image.new("RGB", (640, 480), (100, 120, 140)).save(settings.media_dir / "p.jpg")
    from ak_cinematic_creator.scanner import scan_folder

    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one, connect

    mid = int(fetch_one(db_path, "SELECT id FROM media_files")["id"])
    conn = connect(db_path)
    conn.execute("UPDATE media_files SET format_name='JPEG' WHERE id=?", (mid,))
    conn.close()
    copy = prepare_publish_copy(settings, mid)
    assert copy is None
