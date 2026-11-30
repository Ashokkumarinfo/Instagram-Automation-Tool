"""Environment / dependency self-check.

Used by the ``doctor`` CLI and by the dashboard's system panel. Every check
returns an actionable ``fix`` hint instead of just failing.
"""

from __future__ import annotations

import importlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import Settings

OK = "ok"
WARN = "warn"
FAIL = "fail"
INFO = "info"


@dataclass(slots=True)
class Check:
    key: str
    label: str
    status: str
    detail: str
    fix: str = ""


def _which_version(exe: str, args: list[str]) -> tuple[bool, str]:
    candidate = Path(exe)
    path = str(candidate) if candidate.is_file() else shutil.which(exe)
    if not path:
        return False, f"{exe} not found on PATH"
    try:
        out = subprocess.run(
            [path, *args],
            capture_output=True,
            text=True,
            timeout=15,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{exe} failed to run: {exc}"
    first = (out.stdout or out.stderr or "").strip().splitlines()
    return out.returncode == 0, first[0] if first else f"{exe} present"


def check_python() -> Check:
    version = ".".join(str(p) for p in sys.version_info[:3])
    if sys.version_info < (3, 10):
        return Check("python", "Python", FAIL, f"{version} is too old", "Install Python 3.11 or newer.")
    return Check("python", "Python", OK, f"{version} ({sys.executable})")


def check_packages() -> Check:
    required = {
        "flask": "Flask",
        "PIL": "Pillow",
        "requests": "requests",
        "dotenv": "python-dotenv",
        "watchdog": "watchdog",
        "apscheduler": "APScheduler",
    }
    missing: list[str] = []
    for module, label in required.items():
        try:
            importlib.import_module(module)
        except Exception:
            missing.append(label)
    if missing:
        return Check(
            "packages",
            "Python packages",
            FAIL,
            "missing: " + ", ".join(missing),
            "Run install.bat (or: .venv\\Scripts\\pip install -r requirements.txt)",
        )
    return Check("packages", "Python packages", OK, "all core packages importable")


def check_ffmpeg() -> Check:
    from .tools import resolve_tools

    tools = resolve_tools()
    ok_ff = bool(tools.ffmpeg) and _which_version(tools.ffmpeg, ["-version"])[0]
    ok_probe = bool(tools.ffprobe) and _which_version(tools.ffprobe, ["-version"])[0]
    _, probe_detail = _which_version(tools.ffprobe, ["-version"]) if tools.ffprobe else (False, "")
    if ok_ff and ok_probe:
        return Check("ffmpeg", "FFmpeg / ffprobe", OK, f"{probe_detail} ({tools.ffprobe})")
    missing = [n for n, ok in (("ffmpeg", ok_ff), ("ffprobe", ok_probe)) if not ok]
    return Check(
        "ffmpeg",
        "FFmpeg / ffprobe",
        WARN,
        "missing: " + ", ".join(missing) + " - video inspection will be disabled",
        "winget install Gyan.FFmpeg  (then reopen the terminal)",
    )


def check_media_dir(settings: Settings) -> Check:
    path = settings.media_dir
    if not path.exists():
        return Check(
            "media_dir",
            "Media folder",
            FAIL,
            f"not found: {path}",
            "Create the folder or set AK_MEDIA_DIR in .env",
        )
    if not path.is_dir():
        return Check("media_dir", "Media folder", FAIL, f"not a folder: {path}")
    try:
        count = sum(1 for p in path.iterdir() if p.is_file())
    except OSError as exc:
        return Check("media_dir", "Media folder", FAIL, f"cannot read {path}: {exc}")
    return Check("media_dir", "Media folder", OK, f"{path} ({count} file(s) present)")


def check_db(settings: Settings) -> Check:
    try:
        from .database import get_schema_version, init_db

        init_db(settings.db_path)
        version = get_schema_version(settings.db_path)
        size = settings.db_path.stat().st_size if settings.db_path.exists() else 0
        return Check("db", "SQLite database", OK, f"{settings.db_path.name} schema v{version}, {size} bytes")
    except Exception as exc:  # pragma: no cover - defensive
        return Check("db", "SQLite database", FAIL, f"{type(exc).__name__}: {exc}", "Check data/ permissions")


def check_env_file(settings: Settings) -> Check:
    env_path = settings.repo_root / ".env"
    if env_path.exists():
        return Check("env", ".env file", OK, "present (secrets are loaded from it)")
    return Check(
        "env",
        ".env file",
        WARN,
        "missing - running on defaults",
        "copy .env.example .env  then fill in your values",
    )


def check_telegram(settings: Settings) -> Check:
    if not settings.telegram_configured:
        return Check(
            "telegram",
            "Telegram",
            INFO,
            "not configured (optional)",
            "Set TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID and TELEGRAM_ENABLED=true",
        )
    return Check("telegram", "Telegram", OK, f"configured for chat {settings.masked()['telegram_chat_id']}")


def check_instagram(settings: Settings) -> Check:
    if settings.instagram_configured:
        mode = "DEMO mode still on" if settings.demo_mode else "live publishing enabled"
        return Check("instagram", "Instagram API", OK, f"credentials present - {mode}")
    missing = [
        name
        for name, value in (
            ("IG_USER_ID", settings.ig_user_id),
            ("IG_ACCESS_TOKEN", settings.ig_access_token),
            ("PUBLIC_BASE_URL", settings.public_base_url),
        )
        if not value
    ]
    detail = ", ".join(missing) + " missing" if missing else "PUBLIC_BASE_URL must be an HTTPS URL"
    mode = "demo mode" if settings.demo_mode else "live publishing blocked"
    return Check(
        "instagram",
        "Instagram API",
        INFO if settings.demo_mode else WARN,
        f"{mode} ({detail})",
        "See docs/configuration.md -> Instagram publishing",
    )


def check_ollama(settings: Settings, timeout: float = 1.5) -> Check:
    import requests

    url = f"{settings.ollama_base_url}/api/tags"
    try:
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        models = [m.get("name", "") for m in resp.json().get("models", [])]
    except Exception:
        return Check(
            "ollama",
            "Ollama (local AI)",
            INFO,
            "not reachable - captions use the labelled fallback writer",
            "Install from https://ollama.com/download then: ollama pull llama3.1:8b",
        )
    if not models:
        return Check(
            "ollama",
            "Ollama (local AI)",
            WARN,
            "running, but no models installed",
            "ollama pull llama3.1:8b",
        )
    chosen = settings.ollama_model or models[0]
    if settings.ollama_model and settings.ollama_model not in models:
        return Check(
            "ollama",
            "Ollama (local AI)",
            WARN,
            f"configured model {settings.ollama_model!r} not installed",
            f"ollama pull {settings.ollama_model}",
        )
    return Check("ollama", "Ollama (local AI)", OK, f"{len(models)} model(s); using {chosen}")


def collect_checks(settings: Settings, *, include_network: bool = True) -> list[Check]:
    checks = [
        check_python(),
        check_packages(),
        check_ffmpeg(),
        check_media_dir(settings),
        check_db(settings),
        check_env_file(settings),
        check_telegram(settings),
        check_instagram(settings),
    ]
    if include_network:
        checks.append(check_ollama(settings))
    return checks


def summarize(checks: list[Check]) -> dict[str, int]:
    counts = {OK: 0, WARN: 0, FAIL: 0, INFO: 0}
    for check in checks:
        counts[check.status] = counts.get(check.status, 0) + 1
    return counts
