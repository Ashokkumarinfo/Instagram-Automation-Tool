# AK Cinematic Creator AI

A **local, Windows-only dashboard** that watches your content folder, inspects media
quality, drafts multilingual cinematic captions, and publishes to Instagram **only
after you explicitly approve each post**.

> **Nothing publishes automatically.** Every post is bound to an approval
> fingerprint covering the exact media file and the exact caption. Change either
> one and the approval is void — you must approve again.

- Instagram: **@vibe_with_.ak** (Creator account)
- Watched folder: `D:\Instagram Posts`
- Schedule: **8:30 PM** and **10:00 PM IST**, max **2 successful posts per day**
- Caption languages: **Tamil · English · Tanglish**

---

## Current status

| Stage | Scope | Status |
|---|---|---|
| 1 | Environment, config, SQLite schema, bootable dashboard | ✅ complete |
| 2 | Dashboard, content library, folder scanner | ✅ complete |
| 3 | Image/video quality inspection & previews | ✅ complete |
| 4 | Caption engine (Ollama + labelled fallback) | ✅ complete || 5 | Windows + Telegram notifications | ✅ complete || 6 | Mandatory approval workflow | ✅ complete || 7 | Official Instagram Graph API publishing | ✅ complete || 8 | Research & analytics | ✅ complete || 9 | End-to-end tests & hardening | ✅ complete |
**Stage 1 delivers:** verified Python/FFmpeg install, typed configuration with
secret redaction, the full database schema (media, posts, caption options,
publish attempts, notifications, events, scans, research, analytics, settings),
a live environment self-check (`doctor` + dashboard panel), and a tested Flask
app factory. No publishing, scanning or caption code exists yet — and none is
pretended to exist.

---

## Quick start

```bat
:: from D:\Instagram Tool
install.bat
start.bat
```

`install.bat` finds Python 3.10+, creates `.venv`, installs dependencies, copies
`.env.example` → `.env`, and runs the environment check.
`start.bat` launches the dashboard at <http://127.0.0.1:5000>.

Manual equivalent:

```bat
.venv\Scripts\python.exe -m ak_cinematic_creator.doctor
.venv\Scripts\python.exe -m ak_cinematic_creator
```

---

## What Stage 1 verified on this machine

| Check | Result |
|---|---|
| Python | 3.12.10 in `.venv` |
| Packages | Flask 3.1, Pillow 11.3, watchdog 6.0, APScheduler 3.11, waitress 3.0 |
| FFmpeg / ffprobe | 9.1 full build (auto-discovered under WinGet packages) |
| Media folder | `D:\Instagram Posts` — exists, currently **empty** |
| SQLite | `data/ak_creator.db`, schema v1, WAL mode |
| Telegram | not configured (optional) |
| Instagram | not connected — demo mode |
| Ollama | not installed — caption fallback will be used |

> The media folder is empty right now, so the scanner will have nothing to pick
> up until you drop in JPG/JPEG/PNG/MP4 files.

---

## Architecture

```
ak_cinematic_creator/
├─ app.py              Flask factory, routes, security headers
├─ __main__.py         entry point (waitress)
├─ config.py           typed settings from .env, secret masking
├─ database.py         SQLite schema + safe accessors
├─ logging_setup.py    rotating logs with secret redaction
├─ system_status.py    environment checks (shared by CLI + dashboard)
├─ doctor.py           `python -m ak_cinematic_creator.doctor`
├─ tools.py            FFmpeg/ffprobe discovery
├─ templates/          Jinja pages
├─ static/             CSS / JS / icons
├─ data/               SQLite DB, cache, publish copies   (gitignored)
└─ logs/               rotating logs                       (gitignored)
```

Built modules: `scanner.py`, `services.py`, `library.py`, `security.py`, `tools.py`.
Planned modules: `media_analyzer.py`, `caption_engine.py`,
`notifications.py`, `instagram_publisher.py`, `scheduler.py`,
`trend_research.py`, `analytics.py`.

### Data model (v1)

| Table | Purpose |
|---|---|
| `media_files` | one row per discovered file, SHA-256, probe results, quality |
| `posts` | media + chosen caption + approval lifecycle |
| `caption_options` | the three generated options per generation pass |
| `publish_attempts` | immutable audit trail of every publish try |
| `notifications` | Windows/Telegram delivery log |
| `events` | processing/audit history |
| `scan_runs` | folder scan history |
| `research_notes` | evidence-labelled trend notes |
| `analytics_snapshots` | authorised API metrics only |
| `app_settings` | runtime-editable settings (schedule, pause flag) |

Safety is enforced in SQLite, not just in Python:

- one **active** post per media item (partial unique index);
- an Instagram media id can never be stored twice (partial unique index);
- posts cannot reference missing media (foreign keys on).

---

## Configuration

Copy `.env.example` to `.env` and edit. `.env` is gitignored.

| Variable | Purpose |
|---|---|
| `AK_MEDIA_DIR` | folder to watch (default `D:\Instagram Posts`) |
| `AK_SLOTS` | reminder/prep times, e.g. `20:30,22:00` |
| `AK_MAX_POSTS_PER_DAY` | 1–2 (clamped) |
| `AK_DEMO_MODE` | `true` = never call Instagram |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Telegram notifications |
| `OLLAMA_BASE_URL`, `OLLAMA_MODEL` | local caption model |
| `IG_USER_ID`, `IG_ACCESS_TOKEN` | Instagram Graph API |
| `PUBLIC_BASE_URL` | public https URL the Graph API downloads media from |

Secrets are scrubbed from logs by `RedactionFilter` and are never rendered in
the dashboard (`Settings.masked()` exposes booleans and last-4 digits only).

---

## Important: how Instagram publishing actually works

Meta's official **Instagram Graph API** does not accept file uploads from your
disk. It accepts a **public `https://` URL** and downloads the media itself.
Your laptop is not publicly reachable, so a real publish needs a tunnel
(Cloudflare Tunnel / ngrok) or object storage serving the publishing copy.

Stage 7 will implement this properly and will refuse to claim success unless
Meta returns a media id. Until credentials and a public URL exist, the app runs
in **demo mode** and labels simulated publishes as demo.

Requirements to connect (verify against current Meta docs at Stage 7):
Instagram **Creator/Business** account → linked Facebook Page → Meta app with
`instagram_basic`, `instagram_content_publish`, `pages_read_engagement`,
`pages_show_list` → long-lived access token.

**Never** enter your Instagram password or OTP anywhere in this app. The app
never asks for them.

---

## Security & reliability rules

- `.env` only; no secrets in code, logs, templates or error pages.
- Originals in `D:\Instagram Posts` are **never** modified, moved or deleted.
- Publishing copies are written to `data/publish_copies/` only when needed.
- Duplicate publishing is blocked by DB constraints + approval fingerprints.
- Failed publishes are recorded as `failed`, never as `published`.
- Automation can be paused from the dashboard (Stage 6).
- No browser automation, no unofficial APIs, no engagement farming.

---

## Tests

```bat
.venv\Scripts\python.exe -m pytest
```

Stage 1–9: **95 tests, all passing** — config validation, secret masking, schema
creation/idempotency, uniqueness constraints, transaction rollback, app boot,
health endpoint, security headers, 404 page, static assets, tool discovery.
