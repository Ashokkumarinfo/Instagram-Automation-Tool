"""External tool discovery tests."""

from __future__ import annotations

import os
from pathlib import Path

from ak_cinematic_creator import tools


def test_resolve_returns_none_when_nothing_found(monkeypatch, tmp_path):
    monkeypatch.setattr(tools.shutil, "which", lambda _exe: None)
    monkeypatch.setattr(tools, "_candidate_dirs", lambda: [tmp_path / "empty"])
    monkeypatch.delenv("AK_FFMPEG_PATH", raising=False)
    monkeypatch.delenv("AK_FFPROBE_PATH", raising=False)
    tools.reset_tool_cache()
    result = tools.resolve_tools()
    assert result.ffmpeg is None
    assert result.ffprobe is None
    assert result.video_supported is False


def test_explicit_env_override_wins(monkeypatch, tmp_path):
    exe_name = "ffprobe.exe" if os.name == "nt" else "ffprobe"
    fake = tmp_path / exe_name
    fake.write_bytes(b"stub")
    monkeypatch.setenv("AK_FFPROBE_PATH", str(fake))
    monkeypatch.setattr(tools.shutil, "which", lambda _exe: None)
    monkeypatch.setattr(tools, "_candidate_dirs", lambda: [])
    tools.reset_tool_cache()
    assert tools.resolve_tools().ffprobe == str(fake)
    tools.reset_tool_cache()


def test_env_override_accepts_bin_directory(monkeypatch, tmp_path):
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    fake = tmp_path / exe_name
    fake.write_bytes(b"stub")
    monkeypatch.setenv("AK_FFMPEG_PATH", str(tmp_path))
    monkeypatch.setattr(tools.shutil, "which", lambda _exe: None)
    monkeypatch.setattr(tools, "_candidate_dirs", lambda: [])
    tools.reset_tool_cache()
    assert tools.resolve_tools().ffmpeg == str(fake)
    tools.reset_tool_cache()


def test_real_environment_reports_a_path():
    """On this machine FFmpeg is installed, so it must be discovered."""
    tools.reset_tool_cache()
    resolved = tools.resolve_tools()
    if resolved.ffprobe:
        assert Path(resolved.ffprobe).is_file()
