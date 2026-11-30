"""Approval workflow tests: request, approve, reject, fingerprint binding, limits."""

from __future__ import annotations

import pytest

from ak_cinematic_creator.approval import (
    approve,
    can_publish,
    mark_failed,
    mark_publishing,
    mark_published,
    pending_posts,
    reject,
    request_approval,
)
from ak_cinematic_creator.caption_engine import generate_options, store_options


def _setup_post(settings, db_path):
    from PIL import Image

    Image.new("RGB", (640, 480), (100, 120, 140)).save(settings.media_dir / "p.jpg")
    from ak_cinematic_creator.scanner import scan_folder

    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one

    mid = int(fetch_one(db_path, "SELECT id FROM media_files")["id"])
    options, _ = generate_options(settings, mid)
    post_id = store_options(settings, mid, options)
    return mid, post_id


def test_request_approval_moves_to_pending(settings, db_path):
    _mid, post_id = _setup_post(settings, db_path)
    assert request_approval(settings, post_id) is True
    from ak_cinematic_creator.database import fetch_one

    row = fetch_one(db_path, "SELECT status FROM posts WHERE id=?", (post_id,))
    assert row["status"] == "pending_approval"


def test_approve_sets_fingerprint(settings, db_path):
    _mid, post_id = _setup_post(settings, db_path)
    request_approval(settings, post_id)
    ok, reason = approve(settings, post_id)
    assert ok is True
    from ak_cinematic_creator.database import fetch_one

    row = fetch_one(db_path, "SELECT status, approval_fingerprint, approved_at FROM posts WHERE id=?", (post_id,))
    assert row["status"] == "approved"
    assert row["approval_fingerprint"]
    assert row["approved_at"]


def test_approve_requires_pending_or_draft(settings, db_path):
    _mid, post_id = _setup_post(settings, db_path)
    # published posts cannot be approved
    from ak_cinematic_creator.database import connect, utc_now

    conn = connect(db_path)
    conn.execute("UPDATE posts SET status='published', published_at=? WHERE id=?", (utc_now(), post_id))
    conn.close()
    ok, reason = approve(settings, post_id)
    assert ok is False


def test_reject_and_skip(settings, db_path):
    _mid, post_id = _setup_post(settings, db_path)
    request_approval(settings, post_id)
    assert reject(settings, post_id, note="nope") is True
    from ak_cinematic_creator.database import fetch_one

    assert fetch_one(db_path, "SELECT status FROM posts WHERE id=?", (post_id,))["status"] == "rejected"

    _mid2, post_id2 = _setup_post(settings, db_path)
    request_approval(settings, post_id2)
    assert reject(settings, post_id2, skip=True) is True
    assert fetch_one(db_path, "SELECT status FROM posts WHERE id=?", (post_id2,))["status"] == "skipped"


def test_can_publish_ok(settings, db_path):
    _mid, post_id = _setup_post(settings, db_path)
    request_approval(settings, post_id)
    approve(settings, post_id)
    ok, reason = can_publish(settings, post_id)
    assert ok is True, reason


def test_can_publish_blocks_unapproved(settings, db_path):
    _mid, post_id = _setup_post(settings, db_path)
    ok, reason = can_publish(settings, post_id)
    assert ok is False


def test_can_publish_blocks_after_edit(settings, db_path):
    from ak_cinematic_creator.caption_engine import save_edited_caption

    _mid, post_id = _setup_post(settings, db_path)
    request_approval(settings, post_id)
    approve(settings, post_id)
    save_edited_caption(settings, post_id, {"caption_tamil": "changed"})
    ok, reason = can_publish(settings, post_id)
    assert ok is False
    assert "changed" in reason or "status" in reason


def test_can_publish_blocks_paused(settings, db_path):
    from ak_cinematic_creator.database import setting_set

    _mid, post_id = _setup_post(settings, db_path)
    request_approval(settings, post_id)
    approve(settings, post_id)
    setting_set(db_path, "automation_paused", "1")
    ok, reason = can_publish(settings, post_id)
    assert ok is False
    assert "paused" in reason


def test_can_publish_blocks_daily_limit(settings, db_path):
    from ak_cinematic_creator.database import connect, utc_now

    _mid, post_id = _setup_post(settings, db_path)
    request_approval(settings, post_id)
    approve(settings, post_id)
    # simulate a published post today
    conn = connect(db_path)
    conn.execute(
        "INSERT INTO posts (media_id, status, published_at, created_at, updated_at) VALUES (?,?,?,?,?)",
        (_mid, "published", utc_now(), utc_now(), utc_now()),
    )
    conn.close()
    # max_posts_per_day default 2; insert one more to exceed
    conn = connect(db_path)
    conn.execute(
        "INSERT INTO posts (media_id, status, published_at, created_at, updated_at) VALUES (?,?,?,?,?)",
        (_mid, "published", utc_now(), utc_now(), utc_now()),
    )
    conn.close()
    ok, reason = can_publish(settings, post_id)
    assert ok is False
    assert "limit" in reason


def test_mark_publishing_atomic(settings, db_path):
    _mid, post_id = _setup_post(settings, db_path)
    request_approval(settings, post_id)
    approve(settings, post_id)
    assert mark_publishing(settings, post_id) is True
    # second call fails (no longer approved)
    assert mark_publishing(settings, post_id) is False


def test_concurrent_posts_share_last_slot(settings, db_path, sample_media):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from PIL import Image
    from ak_cinematic_creator.scanner import scan_folder
    from ak_cinematic_creator.database import fetch_one

    settings.max_posts_per_day = 1
    Image.new("RGB", (32, 32)).save(settings.media_dir / "second.jpg")
    scan_folder(settings, trigger="test")
    second_media = fetch_one(db_path, "SELECT id FROM media_files WHERE filename='second.jpg'")["id"]
    posts = []
    for mid in (sample_media, second_media):
        options, _ = generate_options(settings, mid)
        post_id = store_options(settings, mid, options)
        assert approve(settings, post_id)[0]
        posts.append(post_id)

    barrier = Barrier(2)

    def claim(post_id):
        barrier.wait(timeout=5)
        return mark_publishing(settings, post_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, posts)) == [False, True]


def test_mark_published_and_failed(settings, db_path):
    _mid, post_id = _setup_post(settings, db_path)
    request_approval(settings, post_id)
    approve(settings, post_id)
    mark_publishing(settings, post_id)
    mark_published(settings, post_id, ig_media_id="1789", permalink="https://x", is_demo=True)
    from ak_cinematic_creator.database import fetch_one

    row = fetch_one(db_path, "SELECT status, ig_media_id, is_demo FROM posts WHERE id=?", (post_id,))
    assert row["status"] == "published"
    assert row["ig_media_id"] == "1789"
    assert row["is_demo"] == 1

    _mid2, post_id2 = _setup_post(settings, db_path)
    mark_failed(settings, post_id2, "boom")
    row2 = fetch_one(db_path, "SELECT status, last_error, attempt_count FROM posts WHERE id=?", (post_id2,))
    assert row2["status"] == "failed"
    assert row2["last_error"] == "boom"
    assert row2["attempt_count"] == 1


def test_pending_posts(settings, db_path):
    _mid, post_id = _setup_post(settings, db_path)
    request_approval(settings, post_id)
    listed = pending_posts(settings)
    assert any(p["id"] == post_id for p in listed)


def test_fingerprint_binds_media(settings, db_path):
    from ak_cinematic_creator.approval import approval_fingerprint
    from ak_cinematic_creator.database import fetch_one, connect

    _mid, post_id = _setup_post(settings, db_path)
    post = dict(fetch_one(db_path, "SELECT * FROM posts WHERE id=?", (post_id,)))
    conn = connect(db_path)
    sha = conn.execute("SELECT sha256 FROM media_files WHERE id=?", (post["media_id"],)).fetchone()["sha256"]
    conn.close()
    fp1 = approval_fingerprint(sha, post)
    # different media hash -> different fingerprint
    fp2 = approval_fingerprint("0" * 64, post)
    assert fp1 != fp2
