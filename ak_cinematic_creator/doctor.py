"""``python -m ak_cinematic_creator.doctor`` - environment self-check.

Prints a readable report and exits non-zero only when a *blocking* check fails
(Python too old, missing packages, unreadable media folder or database).
"""

from __future__ import annotations

import sys

from .config import build_settings, ensure_runtime_dirs
from .system_status import FAIL, OK, WARN, Check, collect_checks, summarize

_ICON = {OK: "[ OK ]", WARN: "[WARN]", FAIL: "[FAIL]", "info": "[INFO]"}


def _print(checks: list[Check]) -> None:
    width = max(len(c.label) for c in checks)
    print("AK Cinematic Creator AI - environment check")
    print("=" * 62)
    for check in checks:
        print(f"{_ICON.get(check.status, '[????]')} {check.label:<{width}}  {check.detail}")
        if check.fix and check.status in (WARN, FAIL):
            print(f"         -> {check.fix}")
    counts = summarize(checks)
    print("-" * 62)
    print(f"ok={counts[OK]}  warn={counts[WARN]}  fail={counts[FAIL]}  info={counts.get('info', 0)}")


def main() -> int:
    settings = build_settings()
    ensure_runtime_dirs(settings)
    checks = collect_checks(settings)
    _print(checks)
    blocking = [c for c in checks if c.status == FAIL and c.key in {"python", "packages", "media_dir", "db"}]
    if blocking:
        print("\nBlocking problems found. Fix the [FAIL] items above before starting the app.")
        return 1
    print("\nReady. Start the dashboard with start.bat")
    return 0


if __name__ == "__main__":
    sys.exit(main())
