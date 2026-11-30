"""Folder scanner for ``D:\\Instagram Posts``.

Guarantees
----------
* Original files are only ever **read** (opened ``rb``), never written,
  renamed, moved or deleted.
* Duplicate content is detected by SHA-256 and linked to the first copy
  instead of being queued again.
* A file that is still being copied is skipped until it stops changing.
* Replacing a file at the same path invalidates any approval that referenced
  the old bytes.
* Only one scan runs at a time; concurrent requests get ``busy=True``.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings
from .database import connect, json_dumps, log_event, log_event_conn, utc_now

SUPPORTED_EXTENSIONS: dict[str, str] = {
    ".jpg": "image",
    ".jpeg": "image",
    ".png": "image",
    ".mp4": "video",
}

# Files we must never treat as content (Windows temp/lock files, thumbnails).
IGNORED_NAMES = {"thumbs.db", "desktop.ini"}
IGNORED_PREFIXES = ("~$", "._")

HASH_CHUNK = 1024 * 1024
MAX_FILES_PER_SCAN = 5000
_STABILITY_RETRIES = 3

_SCAN_LOCK = threading.Lock()

# outcome -> ScanResult field
_COUNTERS = {
    "added": "added",
    "duplicate": "duplicates",
    "changed": "changed",
    "unchanged": "unchanged",
    "skipped": "skipped",
}


class UnstableFile(Exception):
    """The file changed size/mtime while being hashed (still copying)."""


@dataclass(slots=True)
class ScanResult:
    run_id: int | None = None
    seen: int = 0
    added: int = 0
    duplicates: int = 0
    changed: int = 0
    unchanged: int = 0
    skipped: int = 0
    errors: int = 0
    duration_ms: int = 0
    busy: bool = False
    truncated: bool = False
    messages: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "seen": self.seen,
            "added": self.added,
            "duplicates": self.duplicates,
            "changed": self.changed,
            "unchanged": self.unchanged,
            "skipped": self.skipped,
            "errors": self.errors,
            "duration_ms": self.duration_ms,
            "busy": self.busy,
            "truncated": self.truncated,
            "messages": self.messages[-20:],
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def media_kind(path: Path | str) -> str | None:
    """Return ``image``/``video`` for a supported file, else ``None``."""
    return SUPPORTED_EXTENSIONS.get(Path(path).suffix.lower())


def is_ignored(path: Path) -> bool:
    name = path.name.lower()
    return name in IGNORED_NAMES or name.startswith(IGNORED_PREFIXES) or name.startswith(".")


def is_supported(path: Path) -> bool:
    return media_kind(path) is not None and not is_ignored(path)


def sha256_file(path: Path) -> str:
    """Stream-hash a file, refusing to hash something that is still changing."""
    before = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(HASH_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    after = path.stat()
    if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
        raise UnstableFile(str(path))
    return digest.hexdigest()


def hash_file_stable(path: Path, attempts: int = _STABILITY_RETRIES) -> str:
    last: Exception | None = None
    for _ in range(attempts):
        try:
            return sha256_file(path)
        except UnstableFile as exc:
            last = exc
            time.sleep(1.0)
    raise UnstableFile(str(path)) from last


def iter_media_files(root: Path, limit: int = MAX_FILES_PER_SCAN):
    """Yield supported files under ``root`` (recursive, junk dirs pruned)."""
    if not root.is_dir():
        return
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not d.startswith(".") and d.lower() not in {"$recycle.bin", "system volume information"}
        )
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if not is_supported(path):
                continue
            yield path
            count += 1
            if count >= limit:
                return


def is_inside(path: Path, root: Path) -> bool:
    """True when ``path`` resolves inside ``root`` (symlink-safe)."""
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def display_path(path: str, media_dir: Path) -> str:
    """Relative path for the UI, falling back to the absolute path."""
    try:
        return str(Path(path).relative_to(media_dir))
    except ValueError:
        return path


# ---------------------------------------------------------------------------
# Single-file processing
# ---------------------------------------------------------------------------
def _find_canonical_duplicate(conn, sha256: str, exclude_id: int | None) -> int | None:
    row = conn.execute(
        """SELECT id FROM media_files
           WHERE sha256 = ? AND (? IS NULL OR id <> ?)
           ORDER BY (duplicate_of_id IS NULL) DESC, id ASC
           LIMIT 1""",
        (sha256, exclude_id, exclude_id),
    ).fetchone()
    return int(row["id"]) if row else None


def _invalidate_approvals(conn, media_id: int, reason: str) -> int:
    """Content changed under a post: its approval can no longer be trusted."""
    rows = conn.execute(
        """SELECT id FROM posts
           WHERE media_id = ?
             AND status IN ('draft', 'pending_approval', 'approved')""",
        (media_id,),
    ).fetchall()
    if not rows:
        return 0
    conn.execute(
        """UPDATE posts
           SET status = 'draft',
               approval_fingerprint = NULL,
               approved_at = NULL,
               revision = revision + 1,
               last_error = ?,
               updated_at = ?
           WHERE media_id = ?
             AND status IN ('draft', 'pending_approval', 'approved')""",
        (reason, utc_now(), media_id),
    )
    for row in rows:
        log_event_conn(
            conn,
            "approval",
            "Approval invalidated: media content changed",
            level="warning",
            post_id=int(row["id"]),
            media_id=media_id,
        )
    return len(rows)


def process_file(conn, settings: Settings, path: Path) -> tuple[str, int | None]:
    """Analyse one path. Returns ``(outcome, media_id)``.

    Outcomes: ``added``, ``duplicate``, ``changed``, ``unchanged``, ``skipped``.
    """
    kind = media_kind(path)
    if kind is None or is_ignored(path):
        return "skipped", None

    try:
        stat = path.stat()
    except OSError:
        return "skipped", None
    if stat.st_size <= 0:
        return "skipped", None

    now = utc_now()
    existing = conn.execute("SELECT * FROM media_files WHERE path = ?", (str(path),)).fetchone()

    # Fast path: same size + mtime means we already hashed these exact bytes.
    if (
        existing is not None
        and existing["size_bytes"] == stat.st_size
        and existing["mtime_ns"] == stat.st_mtime_ns
        and existing["sha256"]
    ):
        conn.execute("UPDATE media_files SET last_seen_at = ? WHERE id = ?", (now, existing["id"]))
        return "unchanged", int(existing["id"])

    try:
        digest = hash_file_stable(path)
    except UnstableFile:
        return "skipped", int(existing["id"]) if existing else None

    duplicate_of = _find_canonical_duplicate(conn, digest, existing["id"] if existing else None)

    # -- brand new file --------------------------------------------------
    if existing is None:
        state = "duplicate" if duplicate_of else "detected"
        cur = conn.execute(
            """INSERT INTO media_files
               (path, filename, extension, kind, size_bytes, sha256, duplicate_of_id,
                mtime_ns, last_hash_at, state, first_seen_at, last_seen_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                str(path),
                path.name,
                path.suffix.lower(),
                kind,
                stat.st_size,
                digest,
                duplicate_of,
                stat.st_mtime_ns,
                now,
                state,
                now,
                now,
            ),
        )
        media_id = int(cur.lastrowid)
        outcome = "duplicate" if duplicate_of else "added"
        log_event_conn(
            conn,
            "scan",
            f"{'Duplicate content' if duplicate_of else 'New media'} detected: {path.name}",
            media_id=media_id,
            meta={"sha256": digest[:16], "duplicate_of": duplicate_of},
        )
        return outcome, media_id

    # -- known path ------------------------------------------------------
    content_changed = existing["sha256"] != digest
    if duplicate_of:
        state = "duplicate"
    elif content_changed:
        state = "detected"
    else:
        state = existing["state"]

    if content_changed:
        conn.execute(
            """UPDATE media_files
               SET size_bytes = ?, sha256 = ?, duplicate_of_id = ?, mtime_ns = ?,
                   last_hash_at = ?, last_seen_at = ?, state = ?,
                   width = NULL, height = NULL, aspect_ratio = NULL,
                   duration_seconds = NULL, fps = NULL, codec = NULL, bitrate = NULL,
                   has_audio = NULL, format_name = NULL,
                   quality_status = 'unknown', quality_score = NULL,
                   issues_json = '[]', analysis_json = NULL, thumb_path = NULL,
                   publish_copy_path = NULL, analyzed_at = NULL
               WHERE id = ?""",
            (stat.st_size, digest, duplicate_of, stat.st_mtime_ns, now, now, state, existing["id"]),
        )
        invalidated = _invalidate_approvals(
            conn, int(existing["id"]), "Media content changed - please re-approve"
        )
        log_event_conn(
            conn,
            "scan",
            f"Media content changed: {path.name}",
            level="warning",
            media_id=int(existing["id"]),
            meta={"approvals_invalidated": invalidated},
        )
        return "changed", int(existing["id"])

    conn.execute(
        """UPDATE media_files
           SET size_bytes = ?, sha256 = ?, duplicate_of_id = ?, mtime_ns = ?,
               last_hash_at = ?, last_seen_at = ?, state = ?
           WHERE id = ?""",
        (stat.st_size, digest, duplicate_of, stat.st_mtime_ns, now, now, state, existing["id"]),
    )
    return "unchanged", int(existing["id"])


# ---------------------------------------------------------------------------
# Full folder scan
# ---------------------------------------------------------------------------
def scan_folder(settings: Settings, trigger: str = "manual", limit: int = MAX_FILES_PER_SCAN) -> ScanResult:
    """Scan the media folder. Safe to call from the web thread or the watcher."""
    result = ScanResult()

    if not _SCAN_LOCK.acquire(blocking=False):
        result.busy = True
        result.messages.append("A scan is already running.")
        return result

    started = time.monotonic()
    conn = None
    try:
        root = settings.media_dir
        conn = connect(settings.db_path)  # autocommit: one durable row per file
        cur = conn.execute(
            "INSERT INTO scan_runs (trigger, started_at, files_seen) VALUES (?,?,?)",
            (trigger, utc_now(), 0),
        )
        result.run_id = int(cur.lastrowid)

        if not root.is_dir():
            result.errors += 1
            result.messages.append(f"Media folder not found: {root}")
            _finish_run(conn, result, started, status="missing-folder")
            log_event(settings.db_path, "scan", f"Scan failed: media folder missing ({root})", level="error")
            return result

        for path in iter_media_files(root, limit=limit):
            if result.seen >= limit:
                result.truncated = True
                result.messages.append(f"Stopped at {limit} files.")
                break
            result.seen += 1
            try:
                outcome, _media_id = process_file(conn, settings, path)
            except Exception as exc:  # keep scanning after one bad file
                result.errors += 1
                result.messages.append(f"{path.name}: {type(exc).__name__}")
                log_event_conn(
                    conn,
                    "scan",
                    f"Failed to process {path.name}: {type(exc).__name__}",
                    level="error",
                    meta={"path": str(path)},
                )
                continue
            counter = _COUNTERS.get(outcome)
            if counter:
                setattr(result, counter, getattr(result, counter) + 1)

        _finish_run(conn, result, started)
        log_event(
            settings.db_path,
            "scan",
            f"Scan complete ({trigger}): {result.added} new, {result.duplicates} duplicates, "
            f"{result.errors} errors",
            meta=result.as_dict(),
        )
        if result.added > 0 and trigger != "startup" and not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                from .notifications import notify_new_media

                sample = None
                # best-effort sample filename from the latest added row
                try:
                    row = conn.execute(
                        "SELECT filename FROM media_files ORDER BY id DESC LIMIT 1"
                    ).fetchone()
                    sample = row["filename"] if row else None
                except Exception:
                    sample = None
                notify_new_media(
                    settings,
                    settings.db_path,
                    count=result.added,
                    sample=sample,
                    dashboard_url=f"http://{settings.host}:{settings.port}/",
                )
            except Exception:
                pass
        return result
    finally:
        if conn is not None:
            conn.close()
        _SCAN_LOCK.release()


def _finish_run(conn, result: ScanResult, started: float, status: str = "ok") -> None:
    result.duration_ms = int((time.monotonic() - started) * 1000)
    conn.execute(
        """UPDATE scan_runs
           SET finished_at = ?, files_seen = ?, files_added = ?, duplicates = ?,
               errors = ?, detail = ?
           WHERE id = ?""",
        (
            utc_now(),
            result.seen,
            result.added,
            result.duplicates,
            result.errors,
            json_dumps({"status": status, **result.as_dict()}),
            result.run_id,
        ),
    )


def scan_single(settings: Settings, path: Path) -> tuple[str, int | None]:
    """Process one file (used by the live watcher)."""
    if not is_supported(path) or not is_inside(path, settings.media_dir):
        return "skipped", None
    conn = connect(settings.db_path)
    try:
        return process_file(conn, settings, path)
    finally:
        conn.close()
