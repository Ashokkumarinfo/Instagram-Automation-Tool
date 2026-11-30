"""End-to-end smoke test: scan -> analyze -> caption -> approve -> publish (demo)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from ak_cinematic_creator.approval import approve, can_publish, request_approval
from ak_cinematic_creator.caption_engine import generate_options, store_options
from ak_cinematic_creator.instagram_publisher import publish_post
from ak_cinematic_creator.media_analyzer import analyze_media
from ak_cinematic_creator.scanner import scan_folder


def test_end_to_end_demo_flow(settings, db_path):
    # 1. Drop media
    img = Image.new("RGB", (640, 480), (40, 40, 40))
    px = img.load()
    for y in range(480):
        for x in range(640):
            if (x // 32 + y // 32) % 2 == 0:
                px[x, y] = (220, 200, 180)
    img.save(settings.media_dir / "e2e.jpg")

    # 2. Scan
    scan_result = scan_folder(settings, trigger="e2e")
    assert scan_result.added == 1
    from ak_cinematic_creator.database import fetch_one

    mid = int(fetch_one(db_path, "SELECT id FROM media_files")["id"])

    # 3. Analyze
    analysis = analyze_media(settings, mid)
    assert analysis is not None
    assert analysis.status in {"ok", "warn"}

    # 4. Generate captions
    options, model = generate_options(settings, mid)
    assert len(options) == 3
    post_id = store_options(settings, mid, options)
    assert post_id > 0

    # 5. Request approval + approve
    assert request_approval(settings, post_id) is True
    ok, _ = approve(settings, post_id)
    assert ok is True

    # 6. Publish (demo)
    result = publish_post(settings, db_path, post_id)
    assert result["ok"] is True
    assert result["demo"] is True

    # 7. Verify final state
    post = fetch_one(db_path, "SELECT status, is_demo FROM posts WHERE id=?", (post_id,))
    assert post["status"] == "published"
    assert post["is_demo"] == 1

    # 8. Analytics reflects it
    from ak_cinematic_creator.analytics import publishing_summary

    summary = publishing_summary(settings)
    assert summary["published"] >= 1
