"""Flask application factory for AK Cinematic Creator AI.

Stage 2: dashboard with live queue + content library + folder scanner APIs.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import threading
from datetime import datetime
from pathlib import Path

from flask import (
    Flask,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)

from . import __version__
from .caption_engine import (
    apply_option,
    generate_options,
    get_post,
    latest_post_for_media,
    load_options,
    save_edited_caption,
    store_options,
)
from .approval import (
    approve,
    can_publish,
    pending_posts,
    reject,
    request_approval,
)
from .config import STATIC_DIR, TEMPLATES_DIR, Settings, ensure_runtime_dirs, get_settings
from .database import connect as db_connect, get_schema_version, init_db, utc_now
from .library import dashboard_summary, get_media, list_media, media_counts
from .logging_setup import configure_logging
from .media_analyzer import analyze_media, analyze_pending, get_analysis
from .scanner import MAX_FILES_PER_SCAN, scan_folder
from .security import init_csrf
from .services import manager as service_manager
from .system_status import FAIL, OK, WARN, collect_checks, summarize

log = logging.getLogger("ak_creator.app")

NAV = (
    {"key": "dashboard", "label": "Dashboard", "endpoint": "dashboard", "icon": "grid", "stage": 2},
    {"key": "library", "label": "Content Library", "endpoint": "library", "icon": "film", "stage": 2},
    {"key": "quality", "label": "Quality Report", "endpoint": "quality", "icon": "gauge", "stage": 3},
    {"key": "studio", "label": "Caption Studio", "endpoint": "studio", "icon": "pen", "stage": 4},
    {"key": "pending", "label": "Pending Approval", "endpoint": "pending", "icon": "check", "stage": 6},
    {"key": "research", "label": "Research", "endpoint": "research", "icon": "compass", "stage": 8},
    {"key": "analytics", "label": "Analytics", "endpoint": "analytics", "icon": "chart", "stage": 8},
    {"key": "settings", "label": "Settings", "endpoint": "settings_page", "icon": "sliders", "stage": 5},
)


def create_app(settings: Settings | None = None) -> Flask:
    settings = settings or get_settings()
    ensure_runtime_dirs(settings)
    configure_logging(
        settings.logs_dir,
        level=settings.log_level,
        secrets=settings.secret_values(),
    )
    init_db(settings.db_path)

    app = Flask(__name__, template_folder=str(TEMPLATES_DIR), static_folder=str(STATIC_DIR))
    app.config.update(
        SECRET_KEY=settings.secret_key,
        SETTINGS=settings,
        MAX_CONTENT_LENGTH=512 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=False,
        TEMPLATES_AUTO_RELOAD=True,
        JSON_SORT_KEYS=False,
    )

    init_csrf(app)

    @app.context_processor
    def inject_globals() -> dict:
        paused = False
        try:
            from .database import setting_get

            paused = setting_get(settings.db_path, "automation_paused", "0") == "1"
        except Exception:
            pass
        return {
            "app_name": "AK Cinematic Creator AI",
            "app_version": __version__,
            "nav_items": NAV,
            "active_page": None,
            "now": datetime.now(settings.tz),
            "demo_mode": settings.demo_mode,
            "automation_paused": paused,
            "csrf_token": lambda: app.jinja_env.globals["csrf_token"](),
        }

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )
        if request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    # -- pages ----------------------------------------------------------
    @app.get("/")
    def dashboard():
        summary = dashboard_summary(settings.db_path, settings.tz)
        checks = collect_checks(settings)
        counts = summarize(checks)
        from .approval import approved_posts

        return render_template(
            "dashboard.html",
            active_page="dashboard",
            summary=summary,
            approved_posts=approved_posts(settings),
            counts=counts,
            checks=checks,
            schema_version=get_schema_version(settings.db_path),
            settings_view=settings.masked(),
            has_blocking=counts.get(FAIL, 0) > 0,
            service_status=service_manager.status() if service_manager.settings else {"watcher": {"running": False}},
            max_scan_files=MAX_FILES_PER_SCAN,
        )

    @app.get("/library")
    def library():
        kind = request.args.get("kind") if request.args.get("kind") in {"image", "video"} else None
        state = request.args.get("state") or None
        q = (request.args.get("q") or "").strip() or None
        page = max(1, request.args.get("page", 1, type=int))
        items, total = list_media(settings.db_path, kind=kind, state=state, query=q, page=page, per_page=24)
        pages = max(1, (total + 23) // 24)
        return render_template(
            "library.html",
            active_page="library",
            items=items,
            total=total,
            page=page,
            pages=pages,
            kind=kind,
            state=state,
            q=q or "",
            counts=media_counts(settings.db_path),
            settings_view=settings.masked(),
        )

    @app.get("/media/<int:media_id>/file")
    def media_file(media_id: int):
        row = get_media(settings.db_path, media_id)
        if row is None:
            abort(404)
        preferred = row.get("publish_copy_path")
        path = Path(preferred) if preferred else Path(row["path"])
        if not path.is_file():
            path = Path(row["path"])
        allowed = False
        if path.resolve().is_relative_to(settings.media_dir.resolve()):
            allowed = True
        if preferred and path.resolve().is_relative_to(settings.publish_copy_dir.resolve()):
            allowed = True
        if not path.is_file() or not allowed:
            abort(404)
        mimetype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        # Videos need range support for the <video> element.
        return send_file(path, mimetype=mimetype, conditional=True, max_age=3600)

    # -- API ------------------------------------------------------------
    @app.post("/api/scan")
    def api_scan():
        if service_manager.settings is not None and service_manager.settings is settings:
            if service_manager.scan_running if hasattr(service_manager, "scan_running") else False:
                return jsonify({"status": "busy"}), 409
            service_manager.scan_async("manual")
            return jsonify({"status": "started"}), 202
        # Tests / standalone: run synchronously.
        result = scan_folder(settings, trigger="manual")
        return jsonify({"status": "done", "result": result.as_dict()})

    @app.get("/api/scan/status")
    def api_scan_status():
        if service_manager.settings is not None:
            status = service_manager.status()
            running = getattr(service_manager, "scan_running", False)
            return jsonify({"running": running, "last_scan": status.get("last_scan"), "watcher": status.get("watcher")})
        return jsonify({"running": False, "last_scan": None, "watcher": {"running": False}})

    @app.get("/api/services")
    def api_services():
        if service_manager.settings is not None:
            return jsonify(service_manager.status())
        return jsonify({"watcher": {"running": False}, "last_scan": None})

    @app.post("/api/automation/pause")
    def api_pause():
        from .database import setting_set

        setting_set(settings.db_path, "automation_paused", "1")
        log.info("Automation paused by user")
        return jsonify({"paused": True})

    @app.post("/api/automation/resume")
    def api_resume():
        from .database import setting_set

        setting_set(settings.db_path, "automation_paused", "0")
        log.info("Automation resumed by user")
        return jsonify({"paused": False})

    @app.get("/media/<int:media_id>/thumb")
    def media_thumb(media_id: int):
        row = get_media(settings.db_path, media_id)
        if row is None:
            abort(404)
        thumb = row.get("thumb_path")
        if not thumb or not Path(thumb).is_file():
            abort(404)
        return send_file(thumb, mimetype="image/jpeg", max_age=3600)

    @app.get("/quality")
    def quality():
        from .media_analyzer import get_analysis

        kind = request.args.get("kind") if request.args.get("kind") in {"image", "video"} else None
        status = request.args.get("status") or None
        items, total = list_media(settings.db_path, kind=kind, page=1, per_page=200)
        if status:
            items = [m for m in items if m.get("quality_status") == status]
        analyses = {}
        for m in items:
            a = get_analysis(settings, m["id"])
            if a is not None:
                analyses[m["id"]] = a
        return render_template(
            "quality.html",
            active_page="quality",
            items=items,
            analyses=analyses,
            kind=kind,
            status=status,
            counts=media_counts(settings.db_path),
        )

    @app.post("/api/analyze/<int:media_id>")
    def api_analyze_one(media_id: int):
        result = analyze_media(settings, media_id)
        if result is None:
            abort(404)
        return jsonify({"status": "done", "score": result.score, "quality_status": result.status})

    @app.post("/api/analyze/all")
    def api_analyze_all():
        results = analyze_pending(settings)
        return jsonify({"status": "done", "analyzed": len(results)})

    @app.get("/studio")
    def studio():
        media_id = request.args.get("media_id", type=int)
        selected_media = get_media(settings.db_path, media_id) if media_id else None
        post = latest_post_for_media(settings, media_id) if media_id else None
        options = load_options(settings, post["id"]) if post else []
        # media list for picker (recent first)
        items, _total = list_media(settings.db_path, page=1, per_page=60)
        return render_template(
            "studio.html",
            active_page="studio",
            items=items,
            selected_media=selected_media,
            media_id=media_id,
            post=post,
            options=options,
        )

    @app.post("/api/captions/generate")
    def api_captions_generate():
        data = request.get_json(silent=True) or request.form
        try:
            media_id = int(data.get("media_id"))
        except (TypeError, ValueError, AttributeError):
            media_id = None
        if not media_id:
            abort(400, description="media_id required")
        options, model = generate_options(settings, media_id)
        post_id = store_options(settings, media_id, options)
        return jsonify({"post_id": post_id, "model": model, "options": [o.as_dict() for o in options]})

    @app.post("/api/captions/select")
    def api_captions_select():
        data = request.get_json(silent=True) or {}
        try:
            post_id = int(data.get("post_id"))
            option_index = int(data.get("option_index"))
        except (TypeError, ValueError):
            abort(400, description="post_id and option_index required")
        ok = apply_option(settings, post_id, option_index)
        if not ok:
            abort(400, description="option not found")
        return jsonify({"ok": True})

    @app.post("/api/captions/edit")
    def api_captions_edit():
        data = request.get_json(silent=True) or {}
        try:
            post_id = int(data.get("post_id"))
        except (TypeError, ValueError):
            abort(400, description="post_id required")
        fields = {k: data.get(k, "") for k in (
            "caption_tamil", "caption_english", "caption_tanglish", "tagline",
            "hashtags", "cta", "location_tag", "rationale",
        ) if k in data}
        ok = save_edited_caption(settings, post_id, fields)
        if not ok:
            abort(400, description="nothing to save")
        return jsonify({"ok": True})

    @app.get("/api/captions/<int:post_id>")
    def api_captions_get(post_id: int):
        post = get_post(settings, post_id)
        if post is None:
            abort(404)
        options = load_options(settings, post_id)
        return jsonify({"post": post, "options": [o.as_dict() for o in options]})

    @app.get("/settings")
    def settings_page():
        from .database import setting_get

        paused = setting_get(settings.db_path, "automation_paused", "0") == "1"
        return render_template(
            "settings.html",
            active_page="settings",
            settings_view=settings.masked(),
            automation_paused=paused,
        )

    @app.post("/api/notifications/test")
    def api_notify_test():
        data = request.get_json(silent=True) or request.form
        channel = data.get("channel", "all") if hasattr(data, "get") else "all"
        try:
            channel = str(channel)
        except Exception:
            channel = "all"
        from .notifications import notify_test

        results = notify_test(settings, settings.db_path, channel)
        return jsonify({"results": results})

    @app.get("/pending")
    def pending():
        from .instagram_publisher import build_caption, CAPTION_LIMIT

        posts = pending_posts(settings)
        for post in posts:
            post["publish_caption"] = build_caption(post)
        return render_template("pending.html", active_page="pending", posts=posts, caption_limit=CAPTION_LIMIT)

    @app.post("/api/approve/<int:post_id>")
    def api_approve(post_id: int):
        note = (request.get_json(silent=True) or {}).get("note", "")
        ok, reason = approve(settings, post_id, note=note or "")
        if not ok:
            abort(400, description=reason)
        # notify? optional
        return jsonify({"ok": True, "reason": reason})

    @app.post("/api/reject/<int:post_id>")
    def api_reject(post_id: int):
        data = request.get_json(silent=True) or {}
        skip = bool(data.get("skip"))
        note = data.get("note", "")
        ok = reject(settings, post_id, note=note or "", skip=skip)
        if not ok:
            abort(400, description="cannot reject")
        return jsonify({"ok": True})

    @app.post("/api/request-approval/<int:post_id>")
    def api_request_approval(post_id: int):
        ok = request_approval(settings, post_id)
        if not ok:
            abort(400, description="cannot request approval")
        return jsonify({"ok": True})

    @app.post("/api/reschedule/<int:post_id>")
    def api_reschedule(post_id: int):
        data = request.get_json(silent=True) or {}
        scheduled_at = data.get("scheduled_at")
        conn = db_connect(settings.db_path)
        try:
            conn.execute("UPDATE posts SET scheduled_at=?, updated_at=? WHERE id=?", (scheduled_at, utc_now(), post_id))
        finally:
            conn.close()
        return jsonify({"ok": True})

    @app.post("/api/publish/<int:post_id>")
    def api_publish(post_id: int):
        from .instagram_publisher import publish_post

        result = publish_post(settings, settings.db_path, post_id)
        status = 200 if result.get("ok") else 400
        return jsonify(result), status

    @app.get("/research")
    def research():
        from .trend_research import curated_hashtags, list_notes

        notes = list_notes(settings)
        return render_template("research.html", active_page="research", notes=notes, curated=curated_hashtags())

    @app.post("/api/research/notes")
    def api_research_add():
        data = request.get_json(silent=True) or request.form
        title = (data.get("title") or "").strip()
        if not title:
            abort(400, description="title required")
        from .trend_research import add_note

        note_id = add_note(
            settings,
            title=title,
            source_url=(data.get("source_url") or None),
            source_type=data.get("source_type") or "manual",
            evidence=data.get("evidence") or "manual",
            notes=data.get("notes") or "",
            tags=data.get("tags") or "",
            observed_at=data.get("observed_at") or None,
        )
        return jsonify({"ok": True, "id": note_id})

    @app.post("/api/research/fetch")
    def api_research_fetch():
        data = request.get_json(silent=True) or request.form
        url = (data.get("url") or "").strip()
        if not url:
            abort(400, description="url required")
        from .trend_research import fetch_public_page

        return jsonify(fetch_public_page(settings, url))

    @app.post("/api/research/notes/<int:note_id>/delete")
    def api_research_delete(note_id: int):
        from .trend_research import delete_note

        ok = delete_note(settings, note_id)
        if not ok:
            abort(404)
        return jsonify({"ok": True})

    @app.get("/analytics")
    def analytics():
        from .analytics import content_suggestions, publishing_summary, weekly_observations

        summary = publishing_summary(settings)
        return render_template(
            "analytics.html",
            active_page="analytics",
            summary=summary,
            observations=weekly_observations(settings),
            suggestions=content_suggestions(settings),
            instagram_connected=settings.instagram_configured,
        )

    @app.post("/api/analytics/refresh")
    def api_analytics_refresh():
        from .analytics import refresh_metrics

        return jsonify(refresh_metrics(settings))

    @app.get("/healthz")
    def healthz():
        checks = collect_checks(settings, include_network=False)
        counts = summarize(checks)
        status = "degraded" if counts.get(WARN) or counts.get(FAIL) else "ok"
        return jsonify(
            {
                "status": status,
                "version": __version__,
                "schema_version": get_schema_version(settings.db_path),
                "demo_mode": settings.demo_mode,
                "checks": counts,
                "time": datetime.now(settings.tz).isoformat(timespec="seconds"),
            }
        )

    @app.errorhandler(404)
    def not_found(_err):
        return render_template("error.html", code=404, message="That page does not exist yet."), 404

    @app.errorhandler(400)
    def bad_request(err):
        return render_template("error.html", code=400, message=str(err)), 400

    @app.errorhandler(500)
    def server_error(err):  # pragma: no cover - exercised manually
        log.exception("Unhandled server error: %s", err)
        return render_template("error.html", code=500, message="Something went wrong. See logs/ak_creator.log."), 500

    log.info("App created (version=%s, demo_mode=%s, media_dir=%s)", __version__, settings.demo_mode, settings.media_dir)
    return app


# ---------------------------------------------------------------------------
# ServiceManager extensions (async scan) - attached lazily to avoid import cycle
# ---------------------------------------------------------------------------
def _patch_manager() -> None:
    from .services import ServiceManager

    if getattr(ServiceManager, "_ak_patched", False):
        return

    def scan_async(self, trigger: str = "manual") -> None:
        if getattr(self, "scan_running", False):
            return
        self.scan_running = True
        self.scan_result = None

        def _worker():
            try:
                assert self.settings is not None
                result = scan_folder(self.settings, trigger=trigger)
                self.scan_result = result.as_dict()
                self.last_scan = result.as_dict()
            except Exception as exc:
                self.scan_result = {"error": type(exc).__name__}
            finally:
                self.scan_running = False

        threading.Thread(target=_worker, name="ak-manual-scan", daemon=True).start()

    ServiceManager.scan_async = scan_async
    ServiceManager.scan_running = False
    ServiceManager.scan_result = None
    ServiceManager._ak_patched = True


_patch_manager()


def main() -> None:  # pragma: no cover - entry point
    from waitress import serve

    from .services import manager as svc

    settings = get_settings()
    app = create_app(settings)
    svc.start(settings, run_initial_scan=True)
    url = f"http://{settings.host}:{settings.port}"
    log.info("Serving dashboard at %s", url)
    print(f"\n  AK Cinematic Creator AI  ->  {url}\n")
    try:
        serve(app, host=settings.host, port=settings.port, threads=8, channel_timeout=600)
    finally:
        svc.stop()


if __name__ == "__main__":  # pragma: no cover
    main()
