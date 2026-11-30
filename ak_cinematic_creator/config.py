"""Central configuration for AK Cinematic Creator AI.

All secrets are read from the environment (``.env`` via python-dotenv) and are
never written to logs, templates or API responses. Use :meth:`Settings.masked`
whenever configuration is displayed in the dashboard.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = REPO_ROOT / "ak_cinematic_creator"
TEMPLATES_DIR = PACKAGE_DIR / "web" / "templates"
STATIC_DIR = PACKAGE_DIR / "web" / "static"
ENV_PATH = REPO_ROOT / ".env"

_TRUE = {"1", "true", "yes", "on", "y"}
_FALSE = {"0", "false", "no", "off", "n"}


def _str(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return default if value is None else value.strip()


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    token = raw.strip().lower()
    if token in _TRUE:
        return True
    if token in _FALSE:
        return False
    raise ValueError(f"{name} must be a boolean (got {raw!r})")


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:  # pragma: no cover - defensive
        raise ValueError(f"{name} must be an integer (got {raw!r})") from exc


def _slots(name: str, default: str) -> tuple[str, ...]:
    """Parse ``"20:30,22:00"`` into validated ``("20:30", "22:00")``."""
    raw = os.getenv(name) or default
    slots: list[str] = []
    for chunk in raw.replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split(":")
        if len(parts) != 2:
            raise ValueError(f"{name}: {chunk!r} is not HH:MM")
        hh, mm = (int(p) for p in parts)
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValueError(f"{name}: {chunk!r} is out of range")
        slots.append(f"{hh:02d}:{mm:02d}")
    if not slots:
        raise ValueError(f"{name} must contain at least one HH:MM slot")
    # De-duplicate while keeping the user's order.
    return tuple(dict.fromkeys(slots))


@dataclass(slots=True)
class Settings:
    """Resolved, typed application settings."""

    repo_root: Path
    media_dir: Path
    data_dir: Path
    logs_dir: Path
    cache_dir: Path
    thumb_dir: Path
    preview_dir: Path
    publish_copy_dir: Path
    db_path: Path

    host: str
    port: int
    secret_key: str
    timezone_name: str
    log_level: str
    demo_mode: bool

    slots: tuple[str, ...]
    max_posts_per_day: int

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_enabled: bool = False

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = ""
    ollama_timeout: int = 120

    meta_app_id: str = ""
    meta_app_secret: str = ""
    ig_user_id: str = ""
    ig_access_token: str = ""
    ig_api_version: str = "v23.0"
    public_base_url: str = ""

    warnings: list[str] = field(default_factory=list)

    # -- derived ---------------------------------------------------------
    @property
    def tz(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            return ZoneInfo("UTC")

    @property
    def instagram_configured(self) -> bool:
        from urllib.parse import urlsplit

        try:
            url = urlsplit(self.public_base_url)
            return bool(self.ig_user_id and self.ig_access_token and url.scheme == "https" and url.hostname)
        except ValueError:
            return False

    @property
    def telegram_configured(self) -> bool:
        return bool(self.telegram_enabled and self.telegram_bot_token and self.telegram_chat_id)

    @property
    def ollama_configured(self) -> bool:
        return bool(self.ollama_model)

    # -- secret handling -------------------------------------------------
    def secret_values(self) -> list[str]:
        """Every value that must be scrubbed from logs and responses."""
        return [
            v
            for v in (
                self.secret_key,
                self.telegram_bot_token,
                self.meta_app_secret,
                self.ig_access_token,
            )
            if v
        ]

    def masked(self) -> dict[str, object]:
        """Safe-to-render snapshot. Booleans only for secrets."""
        return {
            "media_dir": str(self.media_dir),
            "host": self.host,
            "port": self.port,
            "timezone": self.timezone_name,
            "log_level": self.log_level,
            "demo_mode": self.demo_mode,
            "slots": list(self.slots),
            "max_posts_per_day": self.max_posts_per_day,
            "telegram_configured": self.telegram_configured,
            "telegram_chat_id": _mask_id(self.telegram_chat_id),
            "ollama_configured": self.ollama_configured,
            "ollama_model": self.ollama_model,
            "ollama_base_url": self.ollama_base_url,
            "instagram_configured": self.instagram_configured,
            "ig_user_id": _mask_id(self.ig_user_id),
            "ig_api_version": self.ig_api_version,
            "public_base_url": self.public_base_url,
            "warnings": list(self.warnings),
        }


def _mask_id(value: str) -> str:
    """Show only the last 4 characters of an identifier."""
    if not value:
        return ""
    return "…" + value[-4:] if len(value) > 4 else "…"


def _load_or_create_secret(data_dir: Path) -> str:
    """Use AK_SECRET_KEY, else persist a generated key under data/."""
    configured = _str("AK_SECRET_KEY")
    if configured:
        return configured
    key_file = data_dir / "secret_key"
    try:
        if key_file.exists():
            existing = key_file.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        data_dir.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_urlsafe(48)
        key_file.write_text(generated, encoding="utf-8")
        try:  # best effort on Windows
            os.chmod(key_file, 0o600)
        except OSError:
            pass
        return generated
    except OSError:
        # Non-fatal: sessions just won't survive a restart.
        return secrets.token_urlsafe(48)


def build_settings(env_path: Path | None = None) -> Settings:
    """Read the environment and build a validated :class:`Settings`."""
    load_dotenv(env_path or ENV_PATH, override=False)

    repo_root = REPO_ROOT
    data_dir = Path(_str("AK_DATA_DIR") or repo_root / "data").expanduser()
    logs_dir = Path(_str("AK_LOGS_DIR") or repo_root / "logs").expanduser()
    cache_dir = data_dir / "cache"

    media_raw = _str("AK_MEDIA_DIR") or r"D:\Instagram Posts"
    media_dir = Path(media_raw).expanduser()

    db_path = Path(_str("AK_DB_PATH") or data_dir / "ak_creator.db").expanduser()

    warnings: list[str] = []
    if not media_dir.exists():
        warnings.append(f"Media folder not found: {media_dir}")
    elif not media_dir.is_dir():
        warnings.append(f"Media path is not a folder: {media_dir}")

    timezone_name = _str("AK_TIMEZONE", "Asia/Kolkata")
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        warnings.append(f"Unknown timezone {timezone_name!r}; falling back to UTC")
        timezone_name = "UTC"

    port = _int("AK_PORT", 5000)
    if not (1 <= port <= 65535):
        raise ValueError("AK_PORT must be between 1 and 65535")

    log_level = _str("AK_LOG_LEVEL", "INFO").upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ValueError(f"AK_LOG_LEVEL must be a standard level (got {log_level!r})")

    settings = Settings(
        repo_root=repo_root,
        media_dir=media_dir,
        data_dir=data_dir,
        logs_dir=logs_dir,
        cache_dir=cache_dir,
        thumb_dir=cache_dir / "thumbs",
        preview_dir=cache_dir / "previews",
        publish_copy_dir=data_dir / "publish_copies",
        db_path=db_path,
        host=_str("AK_HOST", "127.0.0.1"),
        port=port,
        secret_key=_load_or_create_secret(data_dir),
        timezone_name=timezone_name,
        log_level=log_level,
        demo_mode=_bool("AK_DEMO_MODE", True),
        slots=_slots("AK_SLOTS", "20:30,22:00"),
        max_posts_per_day=max(1, min(2, _int("AK_MAX_POSTS_PER_DAY", 2))),
        telegram_bot_token=_str("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_str("TELEGRAM_CHAT_ID"),
        telegram_enabled=_bool("TELEGRAM_ENABLED", False),
        ollama_base_url=_str("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/"),
        ollama_model=_str("OLLAMA_MODEL"),
        ollama_timeout=max(5, _int("OLLAMA_TIMEOUT", 120)),
        meta_app_id=_str("META_APP_ID"),
        meta_app_secret=_str("META_APP_SECRET"),
        ig_user_id=_str("IG_USER_ID"),
        ig_access_token=_str("IG_ACCESS_TOKEN"),
        ig_api_version=_str("IG_API_VERSION", "v23.0"),
        public_base_url=_str("PUBLIC_BASE_URL").rstrip("/"),
        warnings=warnings,
    )

    if settings.demo_mode is False and not settings.instagram_configured:
        settings.warnings.append(
            "AK_DEMO_MODE=false but credentials or the public HTTPS URL are missing or invalid; "
            "live publishing is blocked until configuration is complete."
        )
    return settings


def ensure_runtime_dirs(settings: Settings) -> None:
    """Create every directory the app writes to (never the media folder)."""
    for directory in (
        settings.data_dir,
        settings.logs_dir,
        settings.cache_dir,
        settings.thumb_dir,
        settings.preview_dir,
        settings.publish_copy_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings for the running process."""
    return build_settings()


def reset_settings_cache() -> None:
    """Test helper: drop the cached settings singleton."""
    get_settings.cache_clear()
