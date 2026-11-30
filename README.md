# AK Cinematic Creator

A Windows dashboard for preparing Instagram posts. Scan a folder of photos and videos, review their quality, and draft captions in Tamil, English, and Tanglish. You approve the media and caption together before publishing.

## Run locally

1. Install Python 3.10 or later for Windows. For video analysis and conversion, install FFmpeg with `ffprobe`.
2. Create `D:\Instagram Posts`, or set `AK_MEDIA_DIR` in `.env` to an existing folder.
3. Double-click **`start.bat`**. On first launch it runs `install.bat`, installs dependencies into `.venv`, and creates `.env` from `.env.example`.
4. Open **<http://127.0.0.1:5000>**. Keep the terminal window open while using the dashboard.

## Prepare your first post

| Step | In the dashboard |
| --- | --- |
| Add media | Drop a JPG, JPEG, PNG, or MP4 in the watched folder. Find it in **Library**, or use **Rescan folder**. |
| Review | Use **Quality** to inspect the media. In **Studio**, generate a caption, edit it, and request approval. |
| Approve | Open **Pending Approval** to review the final caption, character count, and media together. |
| Publish | In **Dashboard → Ready to publish**, choose **Simulate publish** for a demo. Live mode uses **Publish to Instagram**. |

Demo mode is the default. A scheduled time records your plan; it does not trigger a post. Source files stay in the watched folder.

## Repository layout

```text
ak_cinematic_creator/         Python application and command-line entry point
  web/templates/              Dashboard pages (Jinja)
  web/static/                 Stylesheets, scripts, and icons
docs/                         Configuration and integration guide
tests/                        Automated tests using temporary media and databases
.env.example                  Settings template
install.bat                   Windows environment setup
start.bat                     Dashboard launcher
```

**Backend map:** `app.py` connects dashboard actions to the backend. `services.py` and `scanner.py` watch and index files; `media_analyzer.py` inspects them. `caption_engine.py`, `approval.py`, and `instagram_publisher.py` handle the workflow from draft to publication. `database.py` manages SQLite storage.

## Configuration and checks

See **[Configuration and integrations](docs/configuration.md)** for live publishing, optional caption generation, and notifications. Local settings, databases, caches, and logs are excluded from Git.

From the repository root after installation:

```bat
:: Check the local environment
.venv\Scripts\python.exe -m ak_cinematic_creator.doctor

:: Run the test suite
.venv\Scripts\python.exe -m pytest
```
