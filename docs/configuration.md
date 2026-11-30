# Configuration and integrations

`install.bat` creates `.env` from [`.env.example`](../.env.example) if needed. Edit `.env`, then restart the dashboard to load new settings.

| Setting | Purpose |
| --- | --- |
| `AK_MEDIA_DIR` | Existing content folder. Defaults to `D:\Instagram Posts`. |
| `AK_HOST`, `AK_PORT` | Dashboard address. The default is `127.0.0.1:5000`. |
| `AK_TIMEZONE`, `AK_SLOTS` | Local timezone and planning slots. Defaults are `Asia/Kolkata` and `20:30,22:00`. |
| `AK_MAX_POSTS_PER_DAY` | Daily publishing limit: 1 or 2. |
| `AK_DEMO_MODE` | `true` simulates publishing; `false` enables the live publishing path. |

## Instagram publishing

Use demo mode to try the full approval workflow without Instagram credentials. For live publishing:

1. Configure a supported Instagram professional account and grant the Meta app the required content publishing permissions.
2. Set `IG_USER_ID` and `IG_ACCESS_TOKEN` in `.env`.
3. Set `PUBLIC_BASE_URL` so Meta can download the approved media over HTTPS at `PUBLIC_BASE_URL/media/<id>/file`. Only the media download route needs to be publicly reachable; keep the dashboard local.
4. Set `AK_DEMO_MODE=false`, restart, and check the dashboard's **System checks**. Configuration checks confirm the settings are present; they do not verify Meta permissions or external reachability.

Publishing still requires approval and a manual click. Incomplete live configuration blocks publication.

## Optional integrations

- **Ollama:** Set `OLLAMA_BASE_URL` and `OLLAMA_MODEL` to use a locally available model. Without it, Studio uses the labelled fallback caption writer.
- **Telegram:** Set `TELEGRAM_ENABLED=true`, `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_CHAT_ID`. Use the notification test in **Settings** to check delivery.

## Local files

By default, the repository's `data/` directory holds the SQLite database, cached previews, and publishing copies. `logs/` contains application logs. These directories and `.env` are local runtime files.
