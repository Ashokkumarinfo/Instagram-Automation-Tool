"""App tests: boots, renders, health endpoint, security headers."""

from __future__ import annotations

from ak_cinematic_creator.app import create_app


def test_dashboard_renders(settings):
    app = create_app(settings)
    app.config.update(TESTING=True)
    client = app.test_client()

    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "AK Cinematic Creator" in html
    assert "Recent activity" in html
    assert "Dashboard" in html


def test_secret_never_rendered(settings):
    app = create_app(settings)
    app.config.update(TESTING=True)
    html = app.test_client().get("/").get_data(as_text=True)
    assert settings.secret_key not in html


def test_health_endpoint(settings):
    app = create_app(settings)
    app.config.update(TESTING=True)
    payload = app.test_client().get("/healthz").get_json()
    assert payload["status"] in {"ok", "degraded"}
    assert payload["schema_version"] == 3
    assert "checks" in payload
    assert payload["demo_mode"] is True


def test_security_headers(settings):
    app = create_app(settings)
    app.config.update(TESTING=True)
    resp = app.test_client().get("/")
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in resp.headers["Content-Security-Policy"]


def test_404_page(settings):
    app = create_app(settings)
    app.config.update(TESTING=True)
    resp = app.test_client().get("/nope")
    assert resp.status_code == 404
    assert "does not exist" in resp.get_data(as_text=True)


def test_static_assets_exist(settings):
    app = create_app(settings)
    app.config.update(TESTING=True)
    client = app.test_client()
    for path in ("/static/css/app.css", "/static/js/app.js", "/static/img/favicon.svg"):
        assert client.get(path).status_code == 200, path


def test_doctor_runs(settings, capsys):
    from ak_cinematic_creator.doctor import main

    code = main()
    out = capsys.readouterr().out
    assert "environment check" in out.lower()
    assert code in (0, 1)
