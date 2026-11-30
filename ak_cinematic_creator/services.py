"""Runtime services: live folder watcher + startup scan.

Kept out of the Flask app factory so tests can build apps without starting
threads. ``main()`` starts them explicitly.
"""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

from .config import Settings
from .scanner import (
    is_inside,
    is_supported,
    scan_folder,
    scan_single,
    MAX_FILES_PER_SCAN,
)

try:  # watchdog is optional at import time for tests
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    _WATCHDOG_AVAILABLE = True
except Exception:  # pragma: no cover - only if watchdog missing
    _WATCHDOG_AVAILABLE = False

    class FileSystemEventHandler:  # type: ignore[no-redef]
        pass

    class Observer:  # type: ignore[no-redef]
        pass


class _Handler(FileSystemEventHandler):
    def __init__(self, watcher: "FolderWatcher") -> None:
        self.watcher = watcher

    def _enqueue(self, path: Path) -> None:
        self.watcher.enqueue(path)

    def on_created(self, event):  # type: ignore[override]
        if not event.is_directory:
            self._enqueue(Path(event.src_path))

    def on_moved(self, event):  # type: ignore[override]
        if not event.is_directory:
            self._enqueue(Path(event.dest_path))

    def on_modified(self, event):  # type: ignore[override]
        if not event.is_directory:
            self._enqueue(Path(event.src_path))


class FolderWatcher:
    """Debounced watcher: only processes a file after it stops changing."""

    def __init__(self, settings: Settings, settle_seconds: float = 2.0) -> None:
        self.settings = settings
        self.settle_seconds = settle_seconds
        self._queue: queue.Queue[Path] = queue.Queue()
        self._recent: dict[str, float] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._observer = None
        self.started_at: float | None = None
        self.processed = 0
        self.errors: list[str] = []

    def enqueue(self, path: Path) -> None:
        if not is_supported(path) or not is_inside(path, self.settings.media_dir):
            return
        key = str(path)
        now = time.monotonic()
        with self._lock:
            last = self._recent.get(key, 0.0)
            if now - last < 3.0:
                return
            self._recent[key] = now
        self._queue.put(path)

    def start(self) -> bool:
        if self._thread is not None:
            return True
        if not _WATCHDOG_AVAILABLE:
            self.errors.append("watchdog is not installed")
            return False
        if not self.settings.media_dir.is_dir():
            self.errors.append(f"media folder not found: {self.settings.media_dir}")
            return False
        self._observer = Observer()
        self._observer.schedule(_Handler(self), str(self.settings.media_dir), recursive=True)
        self._observer.start()
        self._thread = threading.Thread(target=self._run, name="ak-watcher", daemon=True)
        self._thread.start()
        self.started_at = time.time()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=5)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=5)

    def status(self) -> dict:
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "available": _WATCHDOG_AVAILABLE,
            "started_at": self.started_at,
            "processed": self.processed,
            "queued": self._queue.qsize(),
            "errors": self.errors[-5:],
        }

    # -- worker ---------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                path = self._queue.get(timeout=0.5)
            except queue.Empty:
                self._prune_recent()
                continue
            if not self._wait_stable(path):
                continue
            try:
                outcome, _ = scan_single(self.settings, path)
                if outcome not in {"skipped", "unchanged"}:
                    self.processed += 1
            except Exception as exc:
                self.errors.append(f"{path.name}: {type(exc).__name__}")
                if len(self.errors) > 20:
                    del self.errors[:5]

    def _wait_stable(self, path: Path) -> bool:
        deadline = time.monotonic() + 30.0
        last_size = -1
        while time.monotonic() < deadline and not self._stop.is_set():
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                return False
            if size > 0 and size == last_size:
                return True
            last_size = size
            time.sleep(self.settle_seconds)
        return False

    def _prune_recent(self) -> None:
        now = time.monotonic()
        with self._lock:
            stale = [k for k, v in self._recent.items() if now - v > 30.0]
            for k in stale:
                del self._recent[k]


class ServiceManager:
    """Owns the watcher and the one-off startup scan."""

    def __init__(self) -> None:
        self.settings: Settings | None = None
        self.watcher: FolderWatcher | None = None
        self._scan_thread: threading.Thread | None = None
        self.last_scan: dict | None = None
        self._lock = threading.Lock()

    def start(self, settings: Settings, *, run_initial_scan: bool = True) -> None:
        with self._lock:
            if self.settings is not None:
                return
            self.settings = settings
            self.watcher = FolderWatcher(settings)
            self.watcher.start()
            if run_initial_scan:
                self._scan_thread = threading.Thread(
                    target=self._initial_scan, name="ak-initial-scan", daemon=True
                )
                self._scan_thread.start()

    def _initial_scan(self) -> None:
        assert self.settings is not None
        try:
            result = scan_folder(self.settings, trigger="startup")
            self.last_scan = result.as_dict()
        except Exception as exc:
            self.last_scan = {"error": type(exc).__name__}

    def stop(self) -> None:
        with self._lock:
            if self.watcher is not None:
                self.watcher.stop()
                self.watcher = None
            self.settings = None

    def status(self) -> dict:
        return {
            "watcher": self.watcher.status() if self.watcher else {"running": False, "available": _WATCHDOG_AVAILABLE},
            "last_scan": self.last_scan,
        }

    def scan_now(self, trigger: str = "manual") -> dict:
        assert self.settings is not None
        result = scan_folder(self.settings, trigger=trigger)
        self.last_scan = result.as_dict()
        return result.as_dict()


# Module-level singleton used by app.py and main().
manager = ServiceManager()
