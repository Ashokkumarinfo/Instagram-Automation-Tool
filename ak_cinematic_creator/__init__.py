"""AK Cinematic Creator AI - local Instagram content workflow assistant.

A Windows-local dashboard that watches a media folder, inspects media quality,
drafts multilingual cinematic captions, and publishes to Instagram only after
explicit human approval.

Nothing in this package publishes anything without a recorded approval.
"""

from __future__ import annotations

__all__ = ["__version__", "create_app"]

__version__ = "0.1.0"


def create_app(*args, **kwargs):  # pragma: no cover - thin re-export
    """Lazily import the Flask app factory to avoid import cycles."""
    from .app import create_app as _create_app

    return _create_app(*args, **kwargs)
