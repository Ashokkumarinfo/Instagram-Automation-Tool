"""External tool discovery (FFmpeg / ffprobe).

Windows PATH changes only apply to *new* processes, so a freshly installed
FFmpeg is often invisible to a terminal that was already open. We therefore
check PATH first, then the usual install locations, and cache the result.

Override with ``AK_FFMPEG_PATH`` / ``AK_FFPROBE_PATH`` if you keep your own
build somewhere unusual.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ToolPaths:
    ffmpeg: str | None
    ffprobe: str | None

    @property
    def video_supported(self) -> bool:
        return bool(self.ffprobe)


def _candidate_dirs() -> list[Path]:
    dirs: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        winget = Path(local) / "Microsoft" / "WinGet" / "Packages"
        if winget.is_dir():
            try:
                for pkg in winget.glob("Gyan.FFmpeg*"):
                    dirs.extend(sorted(pkg.glob("*/bin")))
            except OSError:
                pass
        dirs.append(Path(local) / "Programs" / "ffmpeg" / "bin")

    program_files = os.environ.get("ProgramFiles")
    if program_files:
        dirs.append(Path(program_files) / "ffmpeg" / "bin")

    dirs.extend(
        [
            Path(r"C:\ffmpeg\bin"),
            Path(r"C:\ProgramData\chocolatey\bin"),
            Path("/usr/local/bin"),
            Path("/opt/homebrew/bin"),
        ]
    )
    return dirs


def _resolve(explicit_env: str, exe: str) -> str | None:
    override = (os.environ.get(explicit_env) or "").strip().strip('"')
    if override:
        path = Path(override)
        if path.is_file():
            return str(path)
        # Allow pointing at the bin directory instead of the exe.
        nested = path / exe
        if nested.is_file():
            return str(nested)

    found = shutil.which(exe)
    if found:
        return found

    for directory in _candidate_dirs():
        candidate = directory / exe
        if candidate.is_file():
            return str(candidate)
    return None


@lru_cache(maxsize=1)
def resolve_tools() -> ToolPaths:
    exe = "ffprobe.exe" if os.name == "nt" else "ffprobe"
    ffmpeg_exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    return ToolPaths(
        ffmpeg=_resolve("AK_FFMPEG_PATH", ffmpeg_exe),
        ffprobe=_resolve("AK_FFPROBE_PATH", exe),
    )


def reset_tool_cache() -> None:
    """Test helper."""
    resolve_tools.cache_clear()
