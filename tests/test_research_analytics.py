"""Research & analytics tests."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from ak_cinematic_creator.analytics import (
    content_suggestions,
    publishing_summary,
    weekly_observations,
)
from ak_cinematic_creator.trend_research import (
    CURATED_HASHTAGS,
    add_note,
    curated_hashtags,
    delete_note,
    fetch_public_page,
    list_notes,
)


def test_curated_hashtags_nonempty():
    c = curated_hashtags()
    assert len(c) >= 3
    for group, tags in c.items():
        assert all(t.startswith("#") for t in tags)


def test_add_and_list_notes(settings, db_path):
    nid = add_note(settings, title="Test note", source_url=None, source_type="manual",
                   evidence="manual", notes="hello", tags="a,b", observed_at=None)
    assert nid > 0
    notes = list_notes(settings)
    assert any(n["id"] == nid for n in notes)
    assert delete_note(settings, nid) is True
    assert not any(n["id"] == nid for n in list_notes(settings))


def test_fetch_public_page_extracts_hashtags(settings, db_path, monkeypatch):
    class FakeResp:
        status_code = 200
        text = "<html><title>Foo</title><body>#hello #world #hello</body></html>"

        def raise_for_status(self):
            pass

    monkeypatch.setattr("ak_cinematic_creator.trend_research.requests.get", lambda *a, **k: FakeResp())
    # bypass robots by making RobotFileParser.read a no-op and can_fetch True
    import ak_cinematic_creator.trend_research as tr

    class FakeRP:
        def set_url(self, u): pass
        def read(self): pass
        def can_fetch(self, *a, **k): return True

    monkeypatch.setattr(tr, "RobotFileParser", lambda: FakeRP())
    # reset rate limit
    tr._last_fetch["ts"] = 0
    result = fetch_public_page(settings, "https://example.com/x")
    assert result["ok"] is True
    assert "note_id" in result
    assert "#hello" in result["hashtags"]
    assert "#world" in result["hashtags"]


def test_fetch_public_page_rejects_bad_url(settings, db_path):
    result = fetch_public_page(settings, "not a url")
    assert result["ok"] is False


def test_publishing_summary_empty(settings, db_path):
    s = publishing_summary(settings)
    assert s["published"] == 0
    assert s["total_posts"] == 0


def test_weekly_observations_empty(settings, db_path):
    obs = weekly_observations(settings)
    assert any("No posts published" in o for o in obs)


def test_content_suggestions(settings, db_path):
    sugg = content_suggestions(settings)
    assert len(sugg) >= 1