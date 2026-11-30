"""Caption engine tests: fallback, Ollama parsing, persistence."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from ak_cinematic_creator.caption_engine import (
    _clean_hashtags,
    _extract_json_array,
    _location_hint,
    apply_option,
    generate_options,
    get_post,
    latest_post_for_media,
    load_options,
    save_edited_caption,
    store_options,
)


def _make_media(settings, db_path):
    from PIL import Image

    img = Image.new("RGB", (640, 480), (100, 120, 140))
    img.save(settings.media_dir / "sunset.jpg")
    from ak_cinematic_creator.scanner import scan_folder

    scan_folder(settings, trigger="test")
    from ak_cinematic_creator.database import fetch_one

    return int(fetch_one(db_path, "SELECT id FROM media_files")["id"])


def test_fallback_generates_three_options(settings, db_path):
    mid = _make_media(settings, db_path)
    options, model = generate_options(settings, mid)
    assert len(options) == 3
    assert "fallback" in model
    for o in options:
        assert o.caption_tamil
        assert o.caption_english
        assert o.caption_tanglish
        assert o.tagline
        assert o.hashtags.startswith("#")
        assert o.rationale


def test_location_hint_from_filename(settings, db_path):
    assert _location_hint("theni_sunset.jpg") == "Theni, Tamil Nadu"
    assert _location_hint("random.jpg") == ""


def test_clean_hashtags_dedups_and_caps():
    out = _clean_hashtags("#a #b #A #c " + " ".join(f"#t{i}" for i in range(20)))
    tags = out.split()
    assert len(tags) <= 12
    assert len(set(t.lower() for t in tags)) == len(tags)


def test_extract_json_array_handles_fences():
    raw = "```json\n[{\"caption_tamil\":\"x\",\"caption_english\":\"y\",\"caption_tanglish\":\"z\",\"tagline\":\"t\",\"hashtags\":\"#a\",\"cta\":\"\",\"location_tag\":\"\",\"rationale\":\"r\"}]\n```"
    data = _extract_json_array(raw)
    assert isinstance(data, list) and len(data) == 1


def test_store_and_load_options(settings, db_path):
    mid = _make_media(settings, db_path)
    options, _ = generate_options(settings, mid)
    post_id = store_options(settings, mid, options)
    assert post_id > 0

    loaded = load_options(settings, post_id)
    assert len(loaded) == 3
    post = get_post(settings, post_id)
    assert post is not None
    assert post["selected_option"] == 0
    assert post["caption_tamil"] == options[0].caption_tamil


def test_apply_option(settings, db_path):
    mid = _make_media(settings, db_path)
    options, _ = generate_options(settings, mid)
    post_id = store_options(settings, mid, options)
    ok = apply_option(settings, post_id, 1)
    assert ok is True
    post = get_post(settings, post_id)
    assert post["selected_option"] == 1
    assert post["caption_tamil"] == options[1].caption_tamil


def test_apply_option_invalid_index(settings, db_path):
    mid = _make_media(settings, db_path)
    options, _ = generate_options(settings, mid)
    post_id = store_options(settings, mid, options)
    assert apply_option(settings, post_id, 99) is False


def test_save_edited_caption(settings, db_path):
    mid = _make_media(settings, db_path)
    options, _ = generate_options(settings, mid)
    post_id = store_options(settings, mid, options)
    ok = save_edited_caption(settings, post_id, {"caption_tamil": "திருத்தப்பட்ட தலைப்பு", "tagline": "புதிய டேக்லைன்"})
    assert ok is True
    post = get_post(settings, post_id)
    assert post["caption_tamil"] == "திருத்தப்பட்ட தலைப்பு"
    assert post["tagline"] == "புதிய டேக்லைன்"
    assert post["selected_option"] == -1


def test_regenerate_creates_new_generation(settings, db_path):
    mid = _make_media(settings, db_path)
    options, _ = generate_options(settings, mid)
    post_id = store_options(settings, mid, options)
    # second generation reuses the same post
    options2, _ = generate_options(settings, mid)
    post_id2 = store_options(settings, mid, options2)
    assert post_id2 == post_id
    loaded = load_options(settings, post_id)
    assert len(loaded) == 3
    # latest generation's options are returned
    assert loaded[0].caption_tamil == options2[0].caption_tamil


def test_latest_post_for_media(settings, db_path):
    mid = _make_media(settings, db_path)
    options, _ = generate_options(settings, mid)
    post_id = store_options(settings, mid, options)
    post = latest_post_for_media(settings, mid)
    assert post is not None
    assert post["id"] == post_id


def test_ollama_path_used_when_available(settings, db_path, monkeypatch):
    mid = _make_media(settings, db_path)
    fake_payload = [{
        "caption_tamil": "டெஸ்ட் தமிழ்",
        "caption_english": "test english",
        "caption_tanglish": "test tanglish",
        "tagline": "test tagline",
        "hashtags": "#x #y",
        "cta": "do it",
        "location_tag": "Theni, Tamil Nadu",
        "rationale": "because test",
    }]
    import ak_cinematic_creator.caption_engine as ce

    monkeypatch.setattr(ce, "pick_model", lambda s: "llama3.1:8b")

    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"response": __import__("json").dumps(fake_payload)}

    monkeypatch.setattr(ce.requests, "post", lambda *a, **k: FakeResp())
    options, model = generate_options(settings, mid)
    assert model == "llama3.1:8b"
    assert options[0].caption_tamil == "டெஸ்ட் தமிழ்"
    assert options[0].model == "llama3.1:8b"


def test_ollama_failure_falls_back(settings, db_path, monkeypatch):
    mid = _make_media(settings, db_path)
    import ak_cinematic_creator.caption_engine as ce

    monkeypatch.setattr(ce, "pick_model", lambda s: "llama3.1:8b")
    monkeypatch.setattr(ce.requests, "post", lambda *a, **k: (_ for _ in ()).throw(Exception("boom")))
    options, model = generate_options(settings, mid)
    assert "fallback" in model
    assert len(options) == 3