"""Caption engine: Ollama (local) with a clearly-labelled fallback writer.

Nothing here claims to know what is in the photo/video. The model is given
only the file type, dimensions and quality notes; the prompt explicitly forbids
inventing facts and asks the model to say so in the rationale when the subject
is unclear. The fallback writer is even more conservative.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import requests

from .config import Settings
from .database import connect, fetch_one, utc_now

OLLAMA_GENERATE = "/api/generate"

PLACE_HINTS = {
    "theni": "Theni, Tamil Nadu",
    "madurai": "Madurai, Tamil Nadu",
    "kodaikanal": "Kodaikanal, Tamil Nadu",
    "ooty": "Ooty, Tamil Nadu",
    "chennai": "Chennai, Tamil Nadu",
    "coimbatore": "Coimbatore, Tamil Nadu",
    "trichy": "Tiruchirappalli, Tamil Nadu",
    "salem": "Salem, Tamil Nadu",
}

FALLBACK_HASHTAGS = [
    "#cinematic", "#tamilcreator", "#theni", "#tamilnadu", "#vibewithak",
    "#lifestyle", "#moodygrams", "#visualstorytelling", "#creatorlife", "#aesthetic",
    "#dailyvibes", "#softlife", "#momentsofmine", "#filmphotography", "#visualdiary",
]


@dataclass(slots=True)
class CaptionOption:
    index: int
    caption_tamil: str = ""
    caption_english: str = ""
    caption_tanglish: str = ""
    tagline: str = ""
    hashtags: str = ""
    cta: str = ""
    location_tag: str = ""
    rationale: str = ""
    model: str = ""

    def as_dict(self) -> dict:
        return {
            "index": self.index,
            "caption_tamil": self.caption_tamil,
            "caption_english": self.caption_english,
            "caption_tanglish": self.caption_tanglish,
            "tagline": self.tagline,
            "hashtags": self.hashtags,
            "cta": self.cta,
            "location_tag": self.location_tag,
            "rationale": self.rationale,
            "model": self.model,
        }


# ---------------------------------------------------------------------------
# Ollama helpers
# ---------------------------------------------------------------------------
def ollama_available(settings: Settings, timeout: float = 2.0) -> tuple[bool, list[str]]:
    """Return (reachable, model_names)."""
    try:
        resp = requests.get(f"{settings.ollama_base_url}/api/tags", timeout=timeout)
        resp.raise_for_status()
        models = [m.get("name", "") for m in resp.json().get("models", []) if m.get("name")]
        return True, models
    except Exception:
        return False, []


def pick_model(settings: Settings) -> str | None:
    """Return the configured Ollama model name, but only if it is installed.

    We deliberately do NOT fall back to "whatever model happens to be installed".
    Small models (3B and under) produce broken Tamil and invented details, so the
    user must name a model explicitly in ``OLLAMA_MODEL`` before AI captions are
    used. With no model configured the labelled template writer is used, which is
    always grammatically correct and never invents facts.
    """
    configured = (settings.ollama_model or "").strip()
    if not configured:
        return None
    reachable, models = ollama_available(settings)
    if not reachable:
        return None
    if configured in models:
        return configured
    # Ollama reports "name:tag"; accept a bare name matching "name:latest".
    for name in models:
        if name == f"{configured}:latest" or name.split(":")[0] == configured:
            return name
    return None


# ---------------------------------------------------------------------------
# Public generation API
# ---------------------------------------------------------------------------
def generate_options(settings: Settings, media_id: int, *, count: int = 3) -> tuple[list[CaptionOption], str]:
    """Generate ``count`` caption options. Returns (options, model_used)."""
    row = _load_media(settings, media_id)
    if row is None:
        raise ValueError(f"media {media_id} not found")

    model = pick_model(settings)
    if model is not None:
        try:
            options = _generate_with_ollama(settings, model, row, count)
            ok, reason = _validate_options(options)
            if ok and len(options) >= 1:
                return options[:count], model
            # AI output was unusable. Never show broken Tamil to the user.
            options = _fallback_options(settings, row, count)
            return options[:count], f"fallback (AI output rejected: {reason})"
        except Exception:
            pass  # fall through to fallback

    options = _fallback_options(settings, row, count)
    return options[:count], "fallback (no AI available)"


def _load_media(settings: Settings, media_id: int):
    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT id, filename, kind, width, height, quality_status, issues_json FROM media_files WHERE id = ?",
            (media_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _media_context(row: dict) -> str:
    issues = row.get("issues_json") or "[]"
    try:
        parsed = json.loads(issues)
        issue_text = "; ".join(f"{i.get('level')}: {i.get('message')}" for i in parsed) or "none recorded"
    except (TypeError, ValueError):
        issue_text = "none recorded"
    w = row.get("width") or "?"
    h = row.get("height") or "?"
    return (
        f"media type: {row.get('kind')}\n"
        f"filename (weak hint only, may be meaningless): {row.get('filename')}\n"
        f"dimensions: {w}x{h}\n"
        f"quality: {row.get('quality_status')} ({issue_text})"
    )


# ---------------------------------------------------------------------------
# Ollama path
# ---------------------------------------------------------------------------
_TAMIL_SCRIPT = re.compile(r"[\u0B80-\u0BFF]")


def _has_tamil_script(text: str) -> bool:
    """True when the text contains Tamil-script characters."""
    return bool(_TAMIL_SCRIPT.search(text or ""))


_LATIN_LETTER = re.compile(r"[A-Za-z]")


def _validate_options(options: list[CaptionOption]) -> tuple[bool, str]:
    """Reject AI output that is structurally wrong.

    Small local models routinely emit Tamil script inside the Tanglish field, or
    leave a language blank. Showing that to the user looks broken, so we fall
    back to the labelled template writer instead.
    """
    if not options:
        return False, "no options"
    for opt in options:
        if not opt.caption_tamil.strip():
            return False, "empty Tamil caption"
        if not opt.caption_english.strip():
            return False, "empty English caption"
        if not opt.caption_tanglish.strip():
            return False, "empty Tanglish caption"
        if not _has_tamil_script(opt.caption_tamil):
            return False, "Tamil caption is not in Tamil script"
        if _has_tamil_script(opt.caption_tanglish):
            return False, "Tanglish caption contains Tamil script"
        if not _LATIN_LETTER.search(opt.caption_tanglish):
            return False, "Tanglish caption is not in Latin letters"
        if _has_tamil_script(opt.caption_english):
            return False, "English caption contains Tamil script"
    # Options must actually differ from each other.
    bodies = {opt.caption_english.strip().lower() for opt in options}
    if len(bodies) < min(2, len(options)):
        return False, "caption options are duplicates"
    return True, "ok"


def _build_prompt(context: str, count: int, *, strict: bool = False) -> str:
    strict_block = ""
    if strict:
        strict_block = """
CRITICAL CORRECTIONS (your previous answer violated these):
- caption_tanglish MUST contain ONLY English/Latin letters, digits, spaces and basic punctuation.
  It must NEVER contain a single Tamil-script character. Write the Tamil words phonetically
  in Latin letters, e.g. "Indha kaatchi romba azhaga irukku".
- caption_tamil must use simple everyday spoken Tamil. Do NOT invent words or mix in
  made-up spellings. Keep sentences short and grammatical.
"""
    return f"""{context}

You write Instagram captions for a cinematic creator.
Creator handle: @vibe_with_.ak — Theni, Tamil Nadu. Lifestyle + cinematic content.
Audience: Tamil speakers and English speakers.

Write {count} DISTINCT caption options. Each option is an object with these keys:
- caption_tamil: Tamil caption, 1-3 short lines, written in Tamil script, simple everyday Tamil
- caption_english: English caption, 1-3 short lines
- caption_tanglish: the SAME idea in Tanglish — Tamil words spelled with LATIN letters only
- tagline: one short cinematic line
- hashtags: 8-12 relevant hashtags, space separated, each starting with #
- cta: one short call to action, or empty string
- location_tag: a place name only if clearly relevant, else empty string
- rationale: 1-2 sentences on why this fits; say plainly if the subject is unclear

Rules:
- caption_tanglish uses ONLY Latin letters. Not one Tamil character. This is mandatory.
- caption_tamil uses only Tamil script. Never transliterate it.
- Do NOT invent facts about the photo or video. If the filename and metadata do not reveal
  the subject, say so in rationale and keep captions neutral and atmospheric.
- Cinematic, natural, authentic, personal. Not spammy. Not generic AI-sounding.
- Do not claim any hashtag is trending. Use evergreen, relevant tags.
- Vary the three options by tone: (1) reflective/cinematic, (2) warm/lifestyle, (3) minimal/poetic.
{strict_block}
Output ONLY a JSON array of {count} objects. No markdown fences, no commentary."""


def _call_ollama(settings: Settings, model: str, context: str, count: int, *, strict: bool) -> list[CaptionOption]:
    resp = requests.post(
        f"{settings.ollama_base_url}/api/generate",
        json={
            "model": model,
            "prompt": _build_prompt(context, count, strict=strict),
            "stream": False,
            "options": {"temperature": 0.7 if strict else 0.8, "num_predict": 1200},
        },
        timeout=settings.ollama_timeout,
    )
    resp.raise_for_status()
    raw = (resp.json().get("response") or "").strip()
    data = _extract_json_array(raw)
    if not isinstance(data, list) or not data:
        raise ValueError("ollama did not return a JSON array")

    options: list[CaptionOption] = []
    for i, item in enumerate(data[:count]):
        if not isinstance(item, dict):
            continue
        options.append(
            CaptionOption(
                index=i,
                caption_tamil=str(item.get("caption_tamil", "")).strip(),
                caption_english=str(item.get("caption_english", "")).strip(),
                caption_tanglish=str(item.get("caption_tanglish", "")).strip(),
                tagline=str(item.get("tagline", "")).strip(),
                hashtags=_clean_hashtags(str(item.get("hashtags", ""))),
                cta=str(item.get("cta", "")).strip(),
                location_tag=str(item.get("location_tag", "")).strip(),
                rationale=str(item.get("rationale", "")).strip(),
                model=model,
            )
        )
    if not options:
        raise ValueError("no valid options parsed")
    return options


def _generate_with_ollama(settings: Settings, model: str, row: dict, count: int) -> list[CaptionOption]:
    context = _media_context(row)
    options = _call_ollama(settings, model, context, count, strict=False)

    # Small models often leak Tamil script into the Tanglish field. Ask once more,
    # explicitly, and keep the corrected answer only if it is actually clean.
    if any(_has_tamil_script(o.caption_tanglish) for o in options):
        try:
            retry = _call_ollama(settings, model, context, count, strict=True)
            if retry and not any(_has_tamil_script(o.caption_tanglish) for o in retry):
                options = retry
        except Exception:
            pass

    # Pad if the model returned fewer than requested.
    while len(options) < count:
        options.append(_fallback_single(settings, row, len(options), model="fallback (padded)"))
    return options


def _extract_json_array(text: str):
    """Pull a JSON array out of a possibly-fenced model response."""
    text = text.strip()
    # Strip markdown fences
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    # Find the outermost array
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1 or end < start:
        raise ValueError("no JSON array found")
    return json.loads(text[start : end + 1])


def _clean_hashtags(text: str) -> str:
    tags = []
    seen = set()
    for token in text.split():
        token = token.strip()
        if not token.startswith("#"):
            token = "#" + token
        if len(token) < 2:
            continue
        key = token.lower()
        if key in seen:
            continue
        seen.add(key)
        tags.append(token)
    return " ".join(tags[:12])


# ---------------------------------------------------------------------------
# Fallback writer (no AI)
# ---------------------------------------------------------------------------
def _location_hint(filename: str) -> str:
    low = (filename or "").lower()
    for key, place in PLACE_HINTS.items():
        if key in low:
            return place
    return ""


def _fallback_options(settings: Settings, row: dict, count: int) -> list[CaptionOption]:
    loc = _location_hint(row.get("filename", ""))
    options = [
        _fallback_cinematic(settings, row, loc),
        _fallback_lifestyle(settings, row, loc),
        _fallback_minimal(settings, row, loc),
    ]
    return options[:count]


def _fallback_single(settings: Settings, row: dict, index: int, model: str = "fallback") -> CaptionOption:
    opts = _fallback_options(settings, row, 3)
    opt = opts[index % len(opts)]
    opt.index = index
    opt.model = model
    return opt


def _fallback_cinematic(settings, row, loc) -> CaptionOption:
    return CaptionOption(
        index=0,
        caption_tamil="ஒவ்வொரு தருணமும் ஒரு கதை. இந்த காட்சியில் இருக்கும் ஒளி, நிறம், உணர்வு — எல்லாமே ஒரு சினிமா போல. 🎬",
        caption_english="Every frame is a story. The light, color, and mood here feel like a quiet scene from a film.",
        caption_tanglish="Ovvoru tharunamum oru kadhai. Indha kaatchiyil irukkum oli, niram, unarvu — ellame oru cinema pola. 🎬",
        tagline="Frames that breathe.",
        hashtags=" ".join(FALLBACK_HASHTAGS[:10]),
        cta="Save this for later inspiration.",
        location_tag=loc,
        rationale="Fallback caption (no AI available). Based only on file type and dimensions; please edit to describe the actual scene. The subject could not be verified from the filename.",
        model="fallback (no AI available)",
    )


def _fallback_lifestyle(settings, row, loc) -> CaptionOption:
    return CaptionOption(
        index=1,
        caption_tamil="சாதாரண நாளின் அசாதாரண அழகு. சின்ன விஷயங்களில் தான் பெரிய மகிழ்ச்சி. ✨",
        caption_english="The extraordinary beauty of an ordinary day. Joy lives in the small things.",
        caption_tanglish="Saadharna naalin asaadharna azhagu. Chinna vishayangalil thaan peria magizhchi. ✨",
        tagline="Small moments, big feeling.",
        hashtags=" ".join(FALLBACK_HASHTAGS[4:14]),
        cta="Tag someone who'd love this.",
        location_tag=loc,
        rationale="Fallback caption (no AI available). Warm lifestyle tone; please edit to match the actual content.",
        model="fallback (no AI available)",
    )


def _fallback_minimal(settings, row, loc) -> CaptionOption:
    return CaptionOption(
        index=2,
        caption_tamil="அமைதியான ஒளி. 🌿",
        caption_english="Quiet light. 🌿",
        caption_tanglish="Amaidhiyaana oli. 🌿",
        tagline="Less noise, more light.",
        hashtags=" ".join(FALLBACK_HASHTAGS[8:16] + FALLBACK_HASHTAGS[:2]),
        cta="",
        location_tag=loc,
        rationale="Fallback caption (no AI available). Minimal tone; please edit to describe the scene.",
        model="fallback (no AI available)",
    )


# ---------------------------------------------------------------------------
# Persistence helpers
# ---------------------------------------------------------------------------
def store_options(settings: Settings, media_id: int, options: list[CaptionOption]) -> int:
    """Create or reuse an active post for ``media_id`` and store the options.

    Returns the post id. Existing active posts are reused (options regenerated).
    """
    conn = connect(settings.db_path)
    try:
        now = utc_now()
        # Find an active (non-terminal) post for this media.
        post = conn.execute(
            "SELECT id FROM posts WHERE media_id = ? AND status IN ('draft','pending_approval','approved') ORDER BY id DESC LIMIT 1",
            (media_id,),
        ).fetchone()
        if post is None:
            cur = conn.execute(
                """INSERT INTO posts (media_id, status, caption_tamil, caption_english, caption_tanglish,
                   tagline, hashtags, cta, location_tag, rationale, revision, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,1,?,?)""",
                (
                    media_id,
                    "draft",
                    options[0].caption_tamil if options else "",
                    options[0].caption_english if options else "",
                    options[0].caption_tanglish if options else "",
                    options[0].tagline if options else "",
                    options[0].hashtags if options else "",
                    options[0].cta if options else "",
                    options[0].location_tag if options else "",
                    options[0].rationale if options else "",
                    now,
                    now,
                ),
            )
            post_id = int(cur.lastrowid)
        else:
            post_id = int(post["id"])
            # Reset to draft and apply option 0 as the current caption.
            opt0 = options[0] if options else None
            conn.execute(
                """UPDATE posts SET status='draft', revision=revision+1,
                   caption_tamil=?, caption_english=?, caption_tanglish=?, tagline=?,
                   hashtags=?, cta=?, location_tag=?, rationale=?,
                   approval_fingerprint=NULL, approved_at=NULL, updated_at=?
                   WHERE id=?""",
                (
                    opt0.caption_tamil if opt0 else "",
                    opt0.caption_english if opt0 else "",
                    opt0.caption_tanglish if opt0 else "",
                    opt0.tagline if opt0 else "",
                    opt0.hashtags if opt0 else "",
                    opt0.cta if opt0 else "",
                    opt0.location_tag if opt0 else "",
                    opt0.rationale if opt0 else "",
                    now,
                    post_id,
                ),
            )

        # Determine next generation number
        gen_row = conn.execute(
            "SELECT COALESCE(MAX(generation), 0) + 1 AS g FROM caption_options WHERE post_id = ?",
            (post_id,),
        ).fetchone()
        generation = int(gen_row["g"])

        for opt in options:
            conn.execute(
                """INSERT INTO caption_options
                   (post_id, option_index, caption_tamil, caption_english, caption_tanglish,
                    tagline, hashtags, cta, location_tag, rationale, model, generation, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    post_id,
                    opt.index,
                    opt.caption_tamil,
                    opt.caption_english,
                    opt.caption_tanglish,
                    opt.tagline,
                    opt.hashtags,
                    opt.cta,
                    opt.location_tag,
                    opt.rationale,
                    opt.model,
                    generation,
                    now,
                ),
            )
        conn.execute("UPDATE posts SET selected_option = 0 WHERE id = ?", (post_id,))
        return post_id
    finally:
        conn.close()


def load_options(settings: Settings, post_id: int) -> list[CaptionOption]:
    """Load the latest generation's options for a post."""
    conn = connect(settings.db_path)
    try:
        gen_row = conn.execute(
            "SELECT COALESCE(MAX(generation), 0) AS g FROM caption_options WHERE post_id = ?",
            (post_id,),
        ).fetchone()
        gen = int(gen_row["g"])
        if gen == 0:
            return []
        rows = conn.execute(
            """SELECT * FROM caption_options WHERE post_id = ? AND generation = ? ORDER BY option_index""",
            (post_id, gen),
        ).fetchall()
        return [
            CaptionOption(
                index=r["option_index"],
                caption_tamil=r["caption_tamil"],
                caption_english=r["caption_english"],
                caption_tanglish=r["caption_tanglish"],
                tagline=r["tagline"],
                hashtags=r["hashtags"],
                cta=r["cta"],
                location_tag=r["location_tag"],
                rationale=r["rationale"],
                model=r["model"],
            )
            for r in rows
        ]
    finally:
        conn.close()


def apply_option(settings: Settings, post_id: int, option_index: int) -> bool:
    """Set the post's current caption to the chosen option."""
    options = load_options(settings, post_id)
    chosen = next((o for o in options if o.index == option_index), None)
    if chosen is None:
        return False
    conn = connect(settings.db_path)
    try:
        now = utc_now()
        conn.execute(
            """UPDATE posts SET caption_tamil=?, caption_english=?, caption_tanglish=?, tagline=?,
               hashtags=?, cta=?, location_tag=?, rationale=?, selected_option=?, revision=revision+1,
               status='draft', approval_fingerprint=NULL, approved_at=NULL, updated_at=? WHERE id=?""",
            (
                chosen.caption_tamil,
                chosen.caption_english,
                chosen.caption_tanglish,
                chosen.tagline,
                chosen.hashtags,
                chosen.cta,
                chosen.location_tag,
                chosen.rationale,
                option_index,
                now,
                post_id,
            ),
        )
        return True
    finally:
        conn.close()


def save_edited_caption(settings: Settings, post_id: int, fields: dict) -> bool:
    """Save a manually edited caption (marks it as edited, not a generated option)."""
    allowed = {"caption_tamil", "caption_english", "caption_tanglish", "tagline", "hashtags", "cta", "location_tag", "rationale"}
    updates = {k: str(v).strip() for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    conn = connect(settings.db_path)
    try:
        now = utc_now()
        cols = ", ".join(f"{k}=?" for k in updates)
        params = list(updates.values()) + [now, post_id]
        conn.execute(
            f"UPDATE posts SET {cols}, selected_option=-1, status='draft', revision=revision+1, "
            f"approval_fingerprint=NULL, approved_at=NULL, updated_at=? WHERE id=?",
            params,
        )
        return True
    finally:
        conn.close()


def get_post(settings: Settings, post_id: int) -> dict | None:
    conn = connect(settings.db_path)
    try:
        row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def latest_post_for_media(settings: Settings, media_id: int) -> dict | None:
    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT * FROM posts WHERE media_id = ? ORDER BY id DESC LIMIT 1",
            (media_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()
