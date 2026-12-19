"""Kpelle Voice - a personal project by Samuel Bondo.

A small FastAPI web app for collecting and checking Kpelle phrases.
Features: PostgreSQL database when DATABASE_URL is set (Neon in
production), SQLite locally otherwise; register/login/logout, dashboard,
add/search phrases, JSON API, and a secret-protected webhook for external
phrase submissions. Tables are created and seeded automatically on startup.
"""
import difflib
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote, urlparse
from contextlib import contextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET = os.environ.get("SESSION_SECRET") or os.environ.get(
    "KPELLE_SECRET", "dev-secret-change-in-production"
)
SESSION_COOKIE = "kpelle_session"
SESSION_TTL = 60 * 60 * 24 * 7  # 7 days

SEED_PHRASES = [
    ("Hello", "Ba tua", ""),
    ("Good morning", "Ya ŋwuŋ", "Ya-wun"),
    ("What is your name?", "ee la wa gbeh", ""),
    ("My name is Samuel Bondo", "nla wa Samuel Bondo", ""),
    ("How are you?", "ku mehn nee", ""),
    ("I'm good / No bad news", "nyun fai na", ""),
    ("Thank you", "ee sha", ""),
]

app = FastAPI(title="Kpelle Voice", version="2.6.0")
app.mount(
    "/static",
    StaticFiles(directory=Path(__file__).resolve().parent / "static"),
    name="static",
)

# Basic in-memory login rate limiting: {username+ip: [fail timestamps]}
_login_fails: dict[str, list[float]] = {}
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW = 300  # seconds


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


def _cookie_secure() -> bool:
    return os.environ.get("COOKIE_SECURE", "").lower() in ("1", "true", "yes")


def _set_session(resp: RedirectResponse, user_id: int) -> RedirectResponse:
    resp.set_cookie(SESSION_COOKIE, make_session(user_id), httponly=True,
                    samesite="lax", secure=_cookie_secure())
    return resp


def database_url() -> str:
    """Normalized DATABASE_URL (Neon gives postgresql://; some hosts give postgres://)."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


IS_POSTGRES = database_url().startswith("postgresql://")


def demo_seeding_allowed() -> bool:
    """Demo admin is for local runs only, never a hosted deployment.

    Allowed only when no real admin env vars are set AND either no
    DATABASE_URL is configured (local SQLite) or ENV=development.
    Whenever DATABASE_URL is set (Neon/Render production), the demo
    account is not seeded, so its well-known local password can never
    become a production login. See CREDENTIALS.md.
    """
    if os.environ.get("ADMIN_USERNAME", "").strip() and os.environ.get("ADMIN_PASSWORD", ""):
        return False
    if database_url() and os.environ.get("ENV", "").strip().lower() != "development":
        return False
    return True
LIKE = "ILIKE" if IS_POSTGRES else "LIKE"  # case-insensitive search on Postgres


def db_path() -> Path:
    return Path(os.environ.get("KPELLE_DB", BASE_DIR / "kpelle.db"))


class _Cursor:
    """Uniform cursor over sqlite3 and psycopg: ? placeholders, dict rows, lastrowid."""

    def __init__(self, cur, postgres: bool):
        self._cur = cur
        self._postgres = postgres
        self._lastrowid = None

    def execute(self, sql, params=()):
        if self._postgres:
            sql = sql.replace("?", "%s")
            if sql.lstrip().upper().startswith("INSERT") and "RETURNING" not in sql.upper():
                sql = sql.rstrip().rstrip(";") + " RETURNING id"
                self._cur.execute(sql, params)
                row = self._cur.fetchone()
                self._lastrowid = row["id"] if row else None
                return self
        self._cur.execute(sql, params)
        self._lastrowid = getattr(self._cur, "lastrowid", None)
        return self

    def executemany(self, sql, seq):
        if self._postgres:
            sql = sql.replace("?", "%s")
        self._cur.executemany(sql, seq)
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    @property
    def lastrowid(self):
        return self._lastrowid


class _Conn:
    def __init__(self, raw, postgres: bool):
        self._raw = raw
        self._postgres = postgres

    def execute(self, sql, params=()):
        return _Cursor(self._raw.cursor(), self._postgres).execute(sql, params)

    def executemany(self, sql, seq):
        return _Cursor(self._raw.cursor(), self._postgres).executemany(sql, seq)


@contextmanager
def get_conn():
    """Yield a DB connection: Neon/Postgres if DATABASE_URL set, else local SQLite."""
    if IS_POSTGRES:
        import psycopg
        from psycopg.rows import dict_row

        raw = psycopg.connect(database_url(), row_factory=dict_row)
    else:
        raw = sqlite3.connect(db_path())
        raw.row_factory = sqlite3.Row
    try:
        yield _Conn(raw, IS_POSTGRES)
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        raw.close()


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000)
    return f"{salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, salt), stored)


def make_session(user_id: int) -> str:
    expiry = int(time.time()) + SESSION_TTL
    payload = f"{user_id}.{expiry}"
    sig = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def current_user(request: Request):
    token = request.cookies.get(SESSION_COOKIE, "")
    parts = token.split(".")
    if len(parts) != 3:
        return None
    user_id, expiry, sig = parts
    payload = f"{user_id}.{expiry}"
    expected = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected) or int(expiry) < time.time():
        return None
    with get_conn() as conn:
        return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def init_db() -> None:
    """Create tables if needed; seed phrases + demo admin only when empty.

    Runs automatically on startup, so deployment needs no manual migration.
    """
    pk = "SERIAL PRIMARY KEY" if IS_POSTGRES else "INTEGER PRIMARY KEY AUTOINCREMENT"
    ts = "TIMESTAMP DEFAULT CURRENT_TIMESTAMP" if IS_POSTGRES else "TEXT DEFAULT CURRENT_TIMESTAMP"
    with get_conn() as conn:
        for ddl in (
            f"""CREATE TABLE IF NOT EXISTS users (
                id {pk},
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                is_admin INTEGER DEFAULT 0,
                created_at {ts}
            )""",
            f"""CREATE TABLE IF NOT EXISTS phrases (
                id {pk},
                english TEXT NOT NULL,
                kpelle TEXT NOT NULL,
                category TEXT DEFAULT 'greetings',
                status TEXT DEFAULT 'checked',
                checked_by TEXT,
                submitted_by TEXT,
                created_at {ts}
            )""",
            f"""CREATE TABLE IF NOT EXISTS recordings (
                id {pk},
                phrase_id INTEGER NOT NULL REFERENCES phrases(id),
                speaker_name TEXT NOT NULL,
                consent INTEGER NOT NULL DEFAULT 0,
                mime_type TEXT NOT NULL,
                audio {"BYTEA" if IS_POSTGRES else "BLOB"},
                storage_provider TEXT NOT NULL DEFAULT 'database',
                external_url TEXT,
                external_id TEXT,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                created_by TEXT,
                created_at {ts}
            )""",
            f"""CREATE TABLE IF NOT EXISTS settings (
                id {pk},
                key TEXT UNIQUE NOT NULL,
                value TEXT NOT NULL
            )""",
            f"""CREATE TABLE IF NOT EXISTS webhook_events (
                id {pk},
                event_type TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at {ts}
            )""",
        ):
            conn.execute(ddl)
        # Migrations for databases created before these columns existed.
        if IS_POSTGRES:
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin INTEGER DEFAULT 0")
            conn.execute("ALTER TABLE phrases ADD COLUMN IF NOT EXISTS phonetic TEXT DEFAULT ''")
            for col, ddl in (
                ("storage_provider", "TEXT NOT NULL DEFAULT 'database'"),
                ("external_url", "TEXT"), ("external_id", "TEXT"),
                ("size_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ):
                conn.execute(f"ALTER TABLE recordings ADD COLUMN IF NOT EXISTS {col} {ddl}")
            conn.execute("ALTER TABLE recordings ALTER COLUMN audio DROP NOT NULL")
            conn.execute("UPDATE recordings SET size_bytes = octet_length(audio) "
                         "WHERE size_bytes = 0 AND audio IS NOT NULL")
        else:
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
            if "is_admin" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0")
            pcols = [r["name"] for r in conn.execute("PRAGMA table_info(phrases)").fetchall()]
            if "phonetic" not in pcols:
                conn.execute("ALTER TABLE phrases ADD COLUMN phonetic TEXT DEFAULT ''")
            rinfo = conn.execute("PRAGMA table_info(recordings)").fetchall()
            rcols = [r["name"] for r in rinfo]
            for col, ddl in (
                ("storage_provider", "TEXT NOT NULL DEFAULT 'database'"),
                ("external_url", "TEXT"), ("external_id", "TEXT"),
                ("size_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col not in rcols:
                    conn.execute(f"ALTER TABLE recordings ADD COLUMN {col} {ddl}")
            # Old databases declared audio NOT NULL; external storage needs
            # it nullable, so rebuild the table once, preserving recordings.
            audio_notnull = any(r["name"] == "audio" and r["notnull"] for r in rinfo)
            if audio_notnull:
                conn.execute("ALTER TABLE recordings RENAME TO recordings_old")
                conn.execute(f"""CREATE TABLE recordings (
                    id {pk}, phrase_id INTEGER NOT NULL REFERENCES phrases(id),
                    speaker_name TEXT NOT NULL, consent INTEGER NOT NULL DEFAULT 0,
                    mime_type TEXT NOT NULL, audio BLOB,
                    storage_provider TEXT NOT NULL DEFAULT 'database',
                    external_url TEXT, external_id TEXT,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    created_by TEXT, created_at {ts})""")
                conn.execute(
                    "INSERT INTO recordings (id, phrase_id, speaker_name, consent, "
                    "mime_type, audio, storage_provider, external_url, external_id, "
                    "size_bytes, created_by, created_at) SELECT id, phrase_id, "
                    "speaker_name, consent, mime_type, audio, storage_provider, "
                    "external_url, external_id, size_bytes, created_by, created_at "
                    "FROM recordings_old")
                conn.execute("DROP TABLE recordings_old")
            conn.execute("UPDATE recordings SET size_bytes = length(audio) "
                         "WHERE size_bytes = 0 AND audio IS NOT NULL")
        count = conn.execute("SELECT COUNT(*) AS c FROM phrases").fetchone()["c"]
        if count == 0:
            conn.executemany(
                "INSERT INTO phrases (english, kpelle, phonetic, category, status, checked_by, submitted_by) "
                "VALUES (?, ?, ?, 'greetings', 'checked', 'Samuel Bondo', 'Samuel Bondo')",
                SEED_PHRASES,
            )
        # Real admin from environment (set ADMIN_USERNAME/ADMIN_PASSWORD on
        # Render). Created or updated on every startup so Samuel can rotate
        # the password just by changing the env var and redeploying.
        admin_user = os.environ.get("ADMIN_USERNAME", "").strip()
        admin_pass = os.environ.get("ADMIN_PASSWORD", "")
        if admin_user and admin_pass:
            existing = conn.execute(
                "SELECT id FROM users WHERE username = ?", (admin_user,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, 1)",
                    (admin_user, hash_password(admin_pass)),
                )
            else:
                conn.execute(
                    "UPDATE users SET password_hash = ?, is_admin = 1 WHERE username = ?",
                    (hash_password(admin_pass), admin_user),
                )
        elif demo_seeding_allowed():
            # Local demo only: seeded once, only when no admin env is set,
            # no DATABASE_URL (hosted) is configured, and users is empty.
            # See CREDENTIALS.md.
            user_count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            if user_count == 0:
                conn.execute(
                    "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, 1)",
                    ("samuel", hash_password("kpelle-demo")),
                )


@app.on_event("startup")
def on_startup() -> None:
    init_db()



# ---------- App identity + locale settings (admin-controlled) ----------
# Stored in the settings table, editable at /admin/settings, applied
# dynamically on every page: app name, tagline, and locale (html lang,
# date formatting, browser speech recognition / device speech language).
DEFAULT_APP_NAME = "Kpelle Voice"
DEFAULT_LOCALE = "en-LR"
DEFAULT_TAGLINE = "Keeping Kpelle written, checked, and ready to be heard."
LOCALE_PRESETS = ("en-LR", "en-US", "en-GB", "fr-FR")
_LOCALE_RE = re.compile(
    r"^[A-Za-z]{2,3}(-[A-Za-z]{4})?(-([A-Za-z]{2}|[0-9]{3}))?"
    r"(-([A-Za-z0-9]{5,8}|[0-9][A-Za-z0-9]{3}))*$")


def normalize_locale(value: str) -> str | None:
    """Validate a BCP-47-ish locale tag; return canonical casing or None."""
    value = (value or "").strip()
    if not _LOCALE_RE.match(value):
        return None
    parts = value.split("-")
    out = [parts[0].lower()]
    for part in parts[1:]:
        if len(part) == 4 and part.isalpha():
            out.append(part.title())       # script, e.g. Latn
        elif len(part) == 2 and part.isalpha():
            out.append(part.upper())       # region, e.g. LR
        else:
            out.append(part.lower())
    return "-".join(out)


def app_settings() -> dict:
    """Current app name / locale / tagline, with defaults when unset."""
    init_db()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT key, value FROM settings WHERE key IN "
            "('app_name', 'locale', 'tagline')").fetchall()
    stored = {r["key"]: (r["value"] or "").strip() for r in rows}
    return {
        "app_name": stored.get("app_name") or DEFAULT_APP_NAME,
        "locale": normalize_locale(stored.get("locale", "")) or DEFAULT_LOCALE,
        "tagline": stored.get("tagline") or DEFAULT_TAGLINE,
    }


_MONTHS = {
    "en": ["January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December"],
    "fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet",
           "août", "septembre", "octobre", "novembre", "décembre"],
}


def format_date(value, locale: str) -> str:
    """Format a stored timestamp for display in the admin-chosen locale."""
    if value is None:
        return ""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    lang = locale.split("-")[0].lower()
    months = _MONTHS.get(lang, _MONTHS["en"])
    if locale == "en-US":
        return f"{months[value.month - 1]} {value.day}, {value.year}"
    if lang == "fr":
        return f"{value.day} {months[value.month - 1]} {value.year}"
    return f"{value.day} {months[value.month - 1]} {value.year}"


# ---------- HTML helpers ----------

def page(title: str, body: str, user=None, status_code: int = 200) -> HTMLResponse:
    cfg = app_settings()
    app_name = html.escape(cfg["app_name"])
    brand_mark = html.escape(next(
        (c.upper() for c in cfg["app_name"] if c.isalpha()), "K"))
    if user:
        settings_link = '<a href="/admin/settings">Settings</a>' if user["is_admin"] else ""
        nav = (
            '<a href="/dashboard">Dashboard</a>' + settings_link +
            '<a href="/phrases/new">Add phrase</a>'
            '<form method="post" action="/logout">'
            '<button type="submit">Logout</button></form>'
        )
    else:
        nav = '<a href="/login">Login</a><a class="nav-cta" href="/register">Join the collection</a>'
    return HTMLResponse(
        f"""<!doctype html><html lang="{cfg["locale"]}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="{app_name}: a personal project by Samuel Bondo collecting checked Kpelle phrases from Liberia, phrase by phrase.">
<title>{html.escape(title)} · {app_name}</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='10' fill='%231c4a30'/%3E%3Ctext x='32' y='45' font-family='Georgia,serif' font-size='38' font-weight='bold' fill='%23faf6ec' text-anchor='middle'%3EK%3C/text%3E%3Crect y='56' width='64' height='8' fill='%23b57f17'/%3E%3C/svg%3E">
<link rel="stylesheet" href="/static/style.css">
</head><body>
<header class="topbar"><div class="topbar-inner">
<a class="brand" href="/"><span class="brand-mark" aria-hidden="true">{brand_mark}</span>
<span><span class="brand-name">{app_name}</span>
<span class="brand-sub">by Samuel Bondo · Liberia</span></span></a>
<nav class="nav" aria-label="Main"><a href="/">Translate</a><a href="/collection">Collection</a>{nav}</nav>
</div></header>
<main>{body}</main>
<footer><div class="wrap footer-inner">
<p><span class="footer-brand">{app_name}</span><br>
{html.escape(cfg["tagline"])}</p>
<p>A personal project by Samuel Bondo, for Liberia.<br>
Every published phrase is checked by a native speaker.</p>
</div></footer>
</body></html>""",
        status_code=status_code,
    )


def recordings_by_phrase(conn) -> dict:
    """Recording metadata (never the audio blob) grouped by phrase id."""
    grouped: dict[int, list] = {}
    for r in conn.execute(
        "SELECT id, phrase_id, speaker_name, mime_type, storage_provider, created_by, created_at "
        "FROM recordings ORDER BY id"
    ).fetchall():
        grouped.setdefault(r["phrase_id"], []).append(r)
    return grouped


_CATEGORIES = ["greetings", "market", "health", "school", "church",
               "transport", "home", "emergencies"]


def phrase_rows(rows, user=None, recordings=None) -> str:
    """Render phrases as a printed phrasebook index, not a table.

    Logged-in users get upload/record controls per phrase; admins also get
    an edit form (transcription control) and recording delete buttons.
    Everything renders from the database, so admin changes show immediately.
    """
    if not rows:
        return '<p class="empty-note">No phrases found. The next one could be yours.</p>'
    recordings = recordings or {}
    locale = app_settings()["locale"]
    items = []
    for i, r in enumerate(rows, start=1):
        pending = r["status"] == "pending"
        by = ""
        if r["status"] == "checked" and r["checked_by"]:
            by = f'<span class="entry-by">Checked by {html.escape(r["checked_by"])}</span>'
        elif pending and r["submitted_by"]:
            by = f'<span class="entry-by">Submitted by {html.escape(r["submitted_by"])}</span>'
        approve = ""
        if user is not None and user["is_admin"] and pending:
            approve = (
                f'<form class="approve-form" method="post" action="/phrases/{r["id"]}/approve">'
                '<button class="btn btn-ochre btn-small" type="submit">Approve</button></form>'
            )
        phonetic = ""
        try:
            phon = r["phonetic"]
        except (KeyError, IndexError):
            phon = ""
        if phon:
            phonetic = f'<div class="entry-phonetic">/{html.escape(phon)}/</div>'

        rec_html = ""
        for rec in recordings.get(r["id"], []):
            delete = ""
            if user is not None and user["is_admin"]:
                delete = (
                    f'<form class="rec-delete" method="post" '
                    f'action="/recordings/{rec["id"]}/delete">'
                    '<button class="btn btn-ghost btn-small" type="submit">Delete</button></form>'
                )
            rec_html += (
                '<div class="recording">'
                f'<audio controls preload="none" src="/recordings/{rec["id"]}/audio"></audio>'
                f'<span class="rec-speaker">Voice: {html.escape(rec["speaker_name"])}'
                f' · stored: {html.escape(rec["storage_provider"] or "database")}'
                f' · {html.escape(format_date(rec["created_at"], locale))}</span>'
                f"{delete}</div>"
            )

        controls = ""
        if user is not None:
            controls = f"""<details class="phrase-controls">
<summary>Add a voice recording</summary>
<form class="rec-form" method="post" enctype="multipart/form-data"
 action="/phrases/{r['id']}/recordings">
<label>Audio file (webm, mp3, wav, ogg, m4a; max 3 MB)
<input type="file" name="audio" accept="audio/*,.webm,.mp3,.wav,.ogg,.m4a"></label>
<button type="button" class="btn btn-ghost btn-small record-btn">Record in browser</button>
<span class="record-status" role="status"></span>
<label>Speaker name<input name="speaker_name" required placeholder="Who is speaking?"></label>
<label class="consent-label"><input type="checkbox" name="consent" value="true" required>
The speaker agreed to this recording being used in the Kpelle app.</label>
<button class="btn btn-small" type="submit">Save recording</button>
</form></details>"""
            if user["is_admin"]:
                cat_options = "".join(
                    f'<option{" selected" if c == r["category"] else ""}>{c}</option>'
                    for c in _CATEGORIES
                )
                controls += f"""<details class="phrase-controls">
<summary>Edit transcription (admin)</summary>
<form class="rec-form" method="post" action="/phrases/{r['id']}/edit">
<label>English<input name="english" required value="{html.escape(r['english'], quote=True)}"></label>
<label>Kpelle<input name="kpelle" required value="{html.escape(r['kpelle'], quote=True)}"></label>
<label>Phonetic (how it sounds)<input name="phonetic" value="{html.escape(phon or '', quote=True)}" placeholder="e.g. Ya-wun"></label>
<label>Category<select name="category">{cat_options}</select></label>
<label>Status<select name="status">
<option value="checked"{" selected" if not pending else ""}>checked</option>
<option value="pending"{" selected" if pending else ""}>pending</option></select></label>
<button class="btn btn-small" type="submit">Save changes</button>
</form></details>"""

        items.append(
            f'<li class="entry"><span class="entry-no">{i:02d}</span>'
            f'<div class="entry-main"><div class="entry-kpelle">{html.escape(r["kpelle"])}</div>'
            f"{phonetic}"
            f'<div class="entry-english">{html.escape(r["english"])}</div>'
            f"{rec_html}{controls}</div>"
            f'<div class="entry-meta"><span class="chip">{html.escape(r["category"] or "general")}</span>'
            f'<span class="badge{" pending" if pending else ""}">{html.escape(r["status"])}</span>'
            f"{by}{approve}</div></li>"
        )
    return '<ol class="entries">' + "".join(items) + "</ol>"


_RECORD_JS = """
<script>
document.querySelectorAll(".rec-form").forEach(function (form) {
  var btn = form.querySelector(".record-btn");
  var status = form.querySelector(".record-status");
  var fileInput = form.querySelector('input[type="file"]');
  if (!btn) return;
  var recorder = null, chunks = [];
  btn.addEventListener("click", function () {
    if (recorder && recorder.state === "recording") { recorder.stop(); return; }
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      status.textContent = "Recording is not supported in this browser. Upload an audio file instead.";
      return;
    }
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      chunks = [];
      recorder = new MediaRecorder(stream);
      recorder.ondataavailable = function (e) { if (e.data.size) chunks.push(e.data); };
      recorder.onstop = function () {
        stream.getTracks().forEach(function (t) { t.stop(); });
        var type = recorder.mimeType || "audio/webm";
        var ext = type.indexOf("mp4") >= 0 ? "m4a" : type.indexOf("ogg") >= 0 ? "ogg" : "webm";
        var file = new File(chunks, "recording." + ext, { type: type });
        try {
          var dt = new DataTransfer(); dt.items.add(file); fileInput.files = dt.files;
          status.textContent = "Recorded. Add the speaker name and consent, then save.";
        } catch (err) {
          status.textContent = "Recording captured but this browser cannot attach it. Upload a file instead.";
        }
        btn.textContent = "Record in browser";
      };
      recorder.start();
      btn.textContent = "Stop recording";
      status.textContent = "Recording\u2026 speak the phrase, then stop.";
    }).catch(function () {
      status.textContent = "Microphone permission was not given. Upload an audio file instead.";
    });
  });
});
</script>
"""


# ---------- Translator ----------

def _normalize(text: str) -> str:
    """Normalize for matching: case, punctuation, apostrophes, contractions."""
    t = (text or "").lower().replace("’", "'").replace("‘", "'")
    t = t.replace("i'm", "i am").replace("im ", "i am ")
    t = re.sub(r"[^a-z0-9ŋɓɛɔɲ\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _match_score(query: str, candidate: str) -> float:
    """Score 0..1: exact, segment (a / b), containment, token + fuzzy match."""
    q, c = _normalize(query), _normalize(candidate)
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0
    segments = [_normalize(s) for s in candidate.split("/")]
    if q in segments:
        return 0.98
    if q in c or c in q:
        return 0.9
    q_tokens, c_tokens = set(q.split()), set(c.split())
    jaccard = len(q_tokens & c_tokens) / len(q_tokens | c_tokens)
    fuzzy = difflib.SequenceMatcher(None, q, c).ratio()
    return max(jaccard, fuzzy * 0.95)


@app.get("/api/translate")
def api_translate(q: str = "", direction: str = "en-kp"):
    """Translate using CHECKED phrases only. Never invents a translation."""
    if direction not in ("en-kp", "kp-en"):
        return JSONResponse(
            {"found": False, "error": "direction must be en-kp or kp-en"},
            status_code=400,
        )
    init_db()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM phrases WHERE status='checked' ORDER BY id"
        ).fetchall()
    src, dst = ("english", "kpelle") if direction == "en-kp" else ("kpelle", "english")
    scored = sorted(
        ((_match_score(q, r[src]), r) for r in rows),
        key=lambda pair: pair[0], reverse=True,
    )
    alternatives = [
        {"input": r[src], "result": r[dst], "category": r["category"]}
        for score, r in scored[1:4] if score >= 0.45
    ]
    best_score, best = scored[0] if scored else (0.0, None)
    if best is not None and best_score >= 0.55 and _normalize(q):
        with get_conn() as conn:
            rec = conn.execute(
                "SELECT id FROM recordings WHERE phrase_id = ? ORDER BY id DESC",
                (best["id"],),
            ).fetchone()
        try:
            phonetic = best["phonetic"] or ""
        except (KeyError, IndexError):
            phonetic = ""
        return {
            "found": True,
            "input": q.strip(),
            "matched": best[src],
            "result": best[dst],
            "phonetic": phonetic,
            "recording_url": f"/recordings/{rec['id']}/audio" if rec else None,
            "category": best["category"],
            "checked_by": best["checked_by"],
            "direction": direction,
            "alternatives": alternatives,
        }
    suggestions = [
        {"input": r[src], "result": r[dst], "category": r["category"]}
        for score, r in scored[:3] if score >= 0.35
    ]
    return {
        "found": False,
        "input": q.strip(),
        "result": None,
        "phonetic": "",
        "recording_url": None,
        "category": None,
        "checked_by": None,
        "direction": direction,
        "alternatives": suggestions,
        "message": "Not in the checked collection yet. We do not guess translations.",
        "submit_url": "/register",
    }


# ---------- Pages ----------

_TRANSLATOR_JS = """
<script>
(function () {
  var direction = "en-kp";
  var input = document.getElementById("tr-input");
  var resultBox = document.getElementById("tr-result");
  var resultText = document.getElementById("tr-result-text");
  var resultMeta = document.getElementById("tr-result-meta");
  var altBox = document.getElementById("tr-alternatives");
  var status = document.getElementById("tr-status");
  var srcLabel = document.getElementById("tr-src-label");
  var dstLabel = document.getElementById("tr-dst-label");
  var btnEnKp = document.getElementById("dir-en-kp");
  var btnKpEn = document.getElementById("dir-kp-en");
  var lastResult = "";
  var lastRecording = null;
  var lastPhonetic = "";

  function setDirection(next) {
    direction = next;
    var enFirst = direction === "en-kp";
    srcLabel.textContent = enFirst ? "English" : "Kpelle";
    dstLabel.textContent = enFirst ? "Kpelle" : "English";
    input.placeholder = enFirst ? "Type or speak English" : "Type Kpelle";
    btnEnKp.setAttribute("aria-pressed", enFirst ? "true" : "false");
    btnKpEn.setAttribute("aria-pressed", enFirst ? "false" : "true");
    btnEnKp.classList.toggle("active", enFirst);
    btnKpEn.classList.toggle("active", !enFirst);
  }
  btnEnKp.addEventListener("click", function () { setDirection("en-kp"); });
  btnKpEn.addEventListener("click", function () { setDirection("kp-en"); });
  document.getElementById("tr-swap").addEventListener("click", function () {
    var old = input.value;
    setDirection(direction === "en-kp" ? "kp-en" : "en-kp");
    if (lastResult) { input.value = lastResult; translate(); }
    else { input.value = old; input.focus(); }
  });

  function showResult(data) {
    resultBox.hidden = false;
    altBox.innerHTML = "";
    if (data.found) {
      lastResult = data.result;
      lastRecording = data.recording_url || null;
      lastPhonetic = data.phonetic || "";
      resultText.textContent = data.result;
      resultText.classList.toggle("is-kpelle", direction === "en-kp");
      resultMeta.textContent = (lastPhonetic ? "/" + lastPhonetic + "/ \u00b7 " : "")
        + "Checked by " + (data.checked_by || "a native speaker")
        + " · " + (data.category || "general")
        + (data.matched && data.matched.toLowerCase() !== data.input.toLowerCase()
           ? " · matched \\u201c" + data.matched + "\\u201d" : "");
      status.textContent = "";
    } else {
      lastResult = ""; lastRecording = null; lastPhonetic = "";
      resultText.textContent = "Not in the checked collection yet.";
      resultText.classList.remove("is-kpelle");
      resultMeta.innerHTML = "We do not guess translations. "
        + '<a href="/register">Join and submit this phrase</a> so a checker can verify it.';
      status.textContent = "";
    }
    (data.alternatives || []).forEach(function (alt) {
      var b = document.createElement("button");
      b.type = "button"; b.className = "alt-chip";
      b.textContent = alt.input + " \\u2192 " + alt.result;
      b.addEventListener("click", function () { input.value = alt.input; translate(); });
      altBox.appendChild(b);
    });
  }

  function translate() {
    var q = input.value.trim();
    if (!q) { status.textContent = "Type or speak a phrase first."; input.focus(); return; }
    status.textContent = "Checking the collection\\u2026";
    fetch("/api/translate?q=" + encodeURIComponent(q) + "&direction=" + direction)
      .then(function (r) { return r.json(); })
      .then(showResult)
      .catch(function () { status.textContent = "Could not reach the collection. Try again."; });
  }
  document.getElementById("tr-go").addEventListener("click", translate);
  input.addEventListener("keydown", function (e) { if (e.key === "Enter") translate(); });

  document.querySelectorAll(".example-chip").forEach(function (chip) {
    chip.addEventListener("click", function () {
      setDirection(chip.getAttribute("data-direction") || "en-kp");
      input.value = chip.getAttribute("data-q");
      translate();
    });
  });

  var micBtn = document.getElementById("tr-mic");
  var Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  micBtn.addEventListener("click", function () {
    if (!Recognition) {
      status.textContent = "Voice input is not supported in this browser. Type the phrase instead.";
      return;
    }
    var rec = new Recognition();
    rec.lang = "__LOCALE__";
    rec.interimResults = false;
    status.textContent = direction === "en-kp" ? "Listening\\u2026 speak English now."
      : "Listening\\u2026 Kpelle voice recognition is still being built, so this may be rough.";
    rec.onresult = function (e) {
      input.value = e.results[0][0].transcript;
      translate();
    };
    rec.onerror = function () { status.textContent = "I did not catch that. Try again or type it."; };
    rec.onend = function () { if (status.textContent.indexOf("Listening") === 0) status.textContent = ""; };
    rec.start();
  });

  document.getElementById("tr-speak").addEventListener("click", function () {
    if (!lastResult) { status.textContent = "Translate a phrase first, then listen."; return; }
    if (lastRecording) {
      var audio = new Audio(lastRecording);
      status.textContent = "Playing the recorded native voice.";
      audio.play().catch(function () { speakWithDevice(); });
      return;
    }
    speakWithDevice();
  });
  function speakWithDevice() {
    if (!("speechSynthesis" in window)) {
      status.textContent = "Speech is not supported in this browser.";
      return;
    }
    var spoken = lastResult.replace(/\\u014b/g, "ng").replace(/\\u0253/g, "b")
      .replace(/\\u025b/g, "eh").replace(/\\u0254/g, "aw").replace(/\\u0272/g, "ny");
    var utter = new SpeechSynthesisUtterance(spoken);
    utter.lang = "__LOCALE__";
    utter.rate = direction === "en-kp" ? 0.82 : 0.95;
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(utter);
    if (direction === "en-kp") {
      status.textContent = "That is a device voice reading the spelling. Recorded native voices are coming.";
    }
  }

  setDirection("en-kp");
})();
</script>
"""

_MIC_SVG = ('<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" '
            'stroke-width="2" stroke-linecap="round" aria-hidden="true">'
            '<rect x="9" y="2" width="6" height="12" rx="3"/>'
            '<path d="M5 10a7 7 0 0 0 14 0M12 19v3"/></svg>')
_SPEAKER_SVG = ('<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" '
                'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<path d="M11 5 6 9H3v6h3l5 4z" fill="currentColor" stroke="none"/>'
                '<path d="M15.5 8.5a5 5 0 0 1 0 7M18.5 5.5a9 9 0 0 1 0 13"/></svg>')
_SWAP_SVG = ('<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" '
             'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
             '<path d="M7 4 3 8l4 4M3 8h13M17 12l4 4-4 4M21 16H8"/></svg>')


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    init_db()
    with get_conn() as conn:
        checked_rows = conn.execute(
            "SELECT * FROM phrases WHERE status='checked' ORDER BY id").fetchall()
        checked = len(checked_rows)
        total = conn.execute("SELECT COUNT(*) AS c FROM phrases").fetchone()["c"]
        categories = conn.execute(
            "SELECT COUNT(DISTINCT category) AS c FROM phrases WHERE status='checked'"
        ).fetchone()["c"]
    # Hero and example chips come from the database, never hard-coded:
    # admin edits and new checked phrases appear immediately.
    hero = checked_rows[0] if checked_rows else None
    hero_word = html.escape(hero["kpelle"]) if hero else "Kpelle"
    hero_gloss = (
        f'“{html.escape(hero["english"])}” — say it, type it, hear it back.'
        if hero else "Say it, type it, hear it back."
    )
    chips = "".join(
        f'<button type="button" class="example-chip" data-direction="en-kp" '
        f'data-q="{html.escape(r["english"], quote=True)}">{html.escape(r["english"])}</button>'
        for r in checked_rows[:3]
    )
    if checked_rows:
        last = checked_rows[-1]
        chips += (
            f'<button type="button" class="example-chip" data-direction="kp-en" '
            f'data-q="{html.escape(last["kpelle"], quote=True)}">{html.escape(last["kpelle"])}</button>'
        )
    user = current_user(request)
    join_action = (
        '<a href="/dashboard">Open your dashboard</a>' if user
        else '<a href="/register">Join and add phrases</a>'
    )
    body = f"""<section class="hero"><div class="wrap hero-grid">
<div class="hero-intro">
<p class="eyebrow">{html.escape(app_settings()["app_name"])} · a personal language project by Samuel Bondo</p>
<h1 class="hero-word">{hero_word}<span class="stop">.</span></h1>
<p class="hero-gloss">{hero_gloss}</p>
<p class="hero-copy">Kpelle is spoken across Liberia, yet a learner searching online
finds guesses. This translator answers only from phrases taught and checked by
native speakers. If a phrase is not checked yet, it says so honestly.</p>
<div class="stat-strip">
<div><div class="stat-num">{checked}</div><div class="stat-label">Checked phrases</div></div>
<div><div class="stat-num">{total}</div><div class="stat-label">Phrases collected</div></div>
<div><div class="stat-num">{categories}</div><div class="stat-label">Categories</div></div>
</div>
<p class="hero-links">{join_action} · <a href="/collection">Browse the checked collection</a></p>
</div>
<div class="translator" aria-label="Kpelle translator">
<div class="translator-head">
<div class="dir-toggle" role="group" aria-label="Translation direction">
<button type="button" id="dir-en-kp" class="dir-btn active" aria-pressed="true">English → Kpelle</button>
<button type="button" id="dir-kp-en" class="dir-btn" aria-pressed="false">Kpelle → English</button>
</div>
<button type="button" id="tr-swap" class="icon-btn" aria-label="Swap direction" title="Swap direction">{_SWAP_SVG}</button>
</div>
<label class="tr-label" id="tr-src-label" for="tr-input">English</label>
<div class="tr-input-row">
<input id="tr-input" type="text" autocomplete="off" enterkeyhint="search"
 placeholder="Type or speak English">
<button type="button" id="tr-mic" class="icon-btn mic-btn" aria-label="Speak instead of typing" title="Speak">{_MIC_SVG}</button>
</div>
<div class="example-chips" aria-label="Try an example">
<span>Try:</span>{chips}
</div>
<button type="button" id="tr-go" class="btn tr-go">Translate</button>
<p class="tr-status" id="tr-status" role="status" aria-live="polite"></p>
<div class="tr-result" id="tr-result" hidden>
<div class="tr-result-top">
<span class="tr-label" id="tr-dst-label">Kpelle</span>
<button type="button" id="tr-speak" class="icon-btn" aria-label="Listen to the translation" title="Listen">{_SPEAKER_SVG}</button>
</div>
<div class="tr-result-text" id="tr-result-text"></div>
<p class="tr-result-meta" id="tr-result-meta"></p>
<div class="tr-alternatives" id="tr-alternatives"></div>
</div>
</div>
</div></section>
<section class="how"><div class="wrap">
<p class="eyebrow">How a phrase earns its place</p>
<div class="how-rows">
<div class="how-row"><span class="how-no">01</span><div>
<h3>Taught by a speaker</h3>
<p>A contributor who speaks Kpelle submits the English and the Kpelle together,
in their own spelling, under a category like greetings, market, or health.</p></div></div>
<div class="how-row"><span class="how-no">02</span><div>
<h3>Checked before it can translate</h3>
<p>New phrases wait as pending. Only checked phrases answer in the translator
above; nothing is published, or invented, on trust alone.</p></div></div>
<div class="how-row"><span class="how-no">03</span><div>
<h3>Ready for voice</h3>
<p>Checked phrases become the foundation for recorded native voices, then for an
offline Kpelle speaking and translation app.</p></div></div>
</div></div></section>
{_TRANSLATOR_JS.replace("__LOCALE__", app_settings()["locale"])}"""
    return page("Translate", body, user)


@app.get("/collection", response_class=HTMLResponse)
def collection(request: Request):
    """The full checked collection lives here, not on the homepage."""
    init_db()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM phrases WHERE status='checked' ORDER BY id").fetchall()
        recs = recordings_by_phrase(conn)
    body = f"""<section class="index-section"><div class="wrap">
<p class="eyebrow">Checked by native speakers</p>
<h2 class="section-title">The checked collection</h2>
<p class="section-note">Every phrase below was taught and verified before publishing.
Spelling follows how the phrases are spoken; a standard orthography guide is part
of the work ahead. <a href="/">Back to the translator</a></p>
{phrase_rows(rows, recordings=recs)}
</div></section>"""
    return page("Collection", body, current_user(request))



@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    body = """<div class="auth-shell"><div class="auth-card">
<p class="eyebrow">Contributors</p>
<h1>Create your account</h1>
<p class="auth-sub">Add Kpelle phrases you know. Each one is checked by a native
speaker before it joins the public collection.</p>
<form method="post" action="/register">
<label>Username<input name="username" required autocomplete="username"></label>
<label>Password<input name="password" type="password" required minlength="8" autocomplete="new-password">
<span class="field-hint">At least 8 characters.</span></label>
<button class="btn" type="submit">Register</button></form>
<p class="auth-alt">Already collecting with us? <a href="/login">Login</a></p>
</div></div>"""
    return page("Register", body, current_user(request))


@app.post("/register")
def register(username: str = Form(...), password: str = Form(...)):
    init_db()
    if len(password) < 8:
        return page("Register", '<div class="auth-shell"><div class="auth-card">'
                                 '<p class="error">Password must be at least 8 characters.</p>'
                                 '<p class="auth-alt"><a href="/register">Try again</a></p></div></div>')
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM users WHERE username = ?", (username.strip(),)
        ).fetchone()
        if existing is not None:
            return page("Register", '<div class="auth-shell"><div class="auth-card">'
                                     '<p class="error">Username already taken.</p>'
                                     '<p class="auth-alt"><a href="/register">Try again</a></p></div></div>')
        cur = conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (?, ?)",
            (username.strip(), hash_password(password)),
        )
        user_id = cur.lastrowid
    return _set_session(RedirectResponse("/dashboard", status_code=303), user_id)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    demo_note = (
        '<div class="demo-note"><strong>Local demo account</strong> — username '
        '<strong>samuel</strong>, password <strong>kpelle-demo</strong>. '
        'Seeded for local runs only; never on a hosted deployment. '
        'See CREDENTIALS.md.</div>'
        if demo_seeding_allowed() else ""
    )
    body = f"""<div class="auth-shell"><div class="auth-card">
<p class="eyebrow">Welcome back</p>
<h1>Login</h1>
<p class="auth-sub">Your dashboard holds every phrase in the collection,
checked and pending.</p>
<form method="post" action="/login">
<label>Username<input name="username" required autocomplete="username"></label>
<label>Password<input name="password" type="password" required autocomplete="current-password"></label>
<button class="btn" type="submit">Login</button></form>
{demo_note}
<p class="auth-alt">New here? <a href="/register">Create an account</a></p>
</div></div>"""
    return page("Login", body, current_user(request))


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    init_db()
    key = f"{username.strip().lower()}|{request.client.host if request.client else ''}"
    now = time.time()
    fails = [t for t in _login_fails.get(key, []) if now - t < LOGIN_WINDOW]
    _login_fails[key] = fails
    if len(fails) >= LOGIN_MAX_FAILS:
        return page("Login", '<div class="auth-shell"><div class="auth-card">'
                              '<p class="error">Too many failed login attempts. '
                              'Please wait a few minutes and try again.</p></div></div>',
                    status_code=429)
    with get_conn() as conn:
        user = conn.execute("SELECT * FROM users WHERE username = ?", (username.strip(),)).fetchone()
    if user is None or not verify_password(password, user["password_hash"]):
        fails.append(now)
        return page("Login", '<div class="auth-shell"><div class="auth-card">'
                              '<p class="error">Invalid username or password.</p>'
                              '<p class="auth-alt"><a href="/login">Try again</a></p></div></div>')
    _login_fails.pop(key, None)
    return _set_session(RedirectResponse("/dashboard", status_code=303), user["id"])


@app.post("/logout")
def logout():
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, q: str = ""):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    with get_conn() as conn:
        if q:
            like = f"%{q}%"
            rows = conn.execute(
                f"SELECT * FROM phrases WHERE english {LIKE} ? OR kpelle {LIKE} ? ORDER BY id DESC",
                (like, like),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM phrases ORDER BY id DESC").fetchall()
        total = conn.execute("SELECT COUNT(*) AS c FROM phrases").fetchone()["c"]
        checked = conn.execute(
            "SELECT COUNT(*) AS c FROM phrases WHERE status='checked'").fetchone()["c"]
        pending = conn.execute(
            "SELECT COUNT(*) AS c FROM phrases WHERE status='pending'").fetchone()["c"]
        recs = recordings_by_phrase(conn)
    role = '<span class="role-badge">Admin · checker</span>' if user["is_admin"] else ""
    pending_note = (
        f"<strong>{pending}</strong> waiting for your check." if user["is_admin"] and pending
        else "Pending phrases appear here until a checker approves them."
    )
    body = f"""<section class="dash-head"><div class="wrap">
<p class="eyebrow">Phrase desk</p>
<h1>Dashboard</h1>
<p class="dash-welcome">Welcome, {html.escape(user['username'])}. {role}</p>
<div class="stat-strip dash-stats">
<div><div class="stat-num">{total}</div><div class="stat-label">Total phrases</div></div>
<div><div class="stat-num">{checked}</div><div class="stat-label">Checked</div></div>
<div><div class="stat-num">{pending}</div><div class="stat-label">Pending</div></div>
</div>
<div class="toolbar">
<form class="search-form" method="get" action="/dashboard" role="search">
<input name="q" value="{html.escape(q)}" placeholder="Search English or Kpelle" aria-label="Search phrases">
<button class="btn btn-ghost" type="submit">Search</button></form>
<a class="btn" href="/phrases/new">Add a phrase</a>
</div>
<p class="result-count">Showing <strong>{len(rows)}</strong> of {total} phrases. {pending_note}</p>
{phrase_rows(rows, user, recs)}
</div></section>
{_RECORD_JS}"""
    return page("Dashboard", body, user)


@app.get("/phrases/new", response_class=HTMLResponse)
def new_phrase_page(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    body = """<div class="auth-shell form-shell"><div class="auth-card">
<p class="eyebrow">New entry</p>
<h1>Add a Kpelle phrase</h1>
<p class="kpelle-preview">Write it the way you say it. A checker reviews every
phrase before it joins the public collection.</p>
<form method="post" action="/phrases/new">
<label>English<input name="english" required placeholder="e.g. Where are you from?"></label>
<label>Kpelle<input name="kpelle" required placeholder="The phrase as you speak it"></label>
<label>Phonetic (how it sounds)<input name="phonetic" placeholder="Optional, e.g. Ya-wun"></label>
<label>Category<select name="category">
<option>greetings</option><option>market</option><option>health</option>
<option>school</option><option>church</option><option>transport</option>
<option>home</option><option>emergencies</option></select></label>
<button class="btn" type="submit">Save phrase for checking</button></form>
<p class="auth-alt"><a href="/dashboard">Back to the dashboard</a></p>
</div></div>"""
    return page("Add phrase", body, user)


@app.post("/phrases/new")
def create_phrase(request: Request, english: str = Form(...), kpelle: str = Form(...),
                  category: str = Form("greetings"), phonetic: str = Form("")):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO phrases (english, kpelle, phonetic, category, status, submitted_by) "
            "VALUES (?, ?, ?, ?, 'pending', ?)",
            (english.strip(), kpelle.strip(), phonetic.strip(), category, user["username"]),
        )
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/phrases/{phrase_id}/approve")
def approve_phrase(request: Request, phrase_id: int):
    """Admin only: mark a pending phrase as checked (published)."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if not user["is_admin"]:
        return HTMLResponse("Forbidden: admin only", status_code=403)
    with get_conn() as conn:
        conn.execute(
            "UPDATE phrases SET status = 'checked', checked_by = ? WHERE id = ?",
            (user["username"], phrase_id),
        )
    return RedirectResponse("/dashboard", status_code=303)



# ---------- Voice storage providers (admin-controlled) ----------
# Admin chooses where NEW recordings are stored at /admin/settings:
# database (Neon BYTEA, default), cloudinary, or s3 (Cloudflare R2 / AWS S3 /
# Supabase Storage S3). Old recordings always play from where they live.
STORAGE_PROVIDERS = ("database", "cloudinary", "s3")
_PROVIDER_ENV = {
    "database": (),
    "cloudinary": ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"),
    "s3": ("S3_ENDPOINT", "S3_BUCKET", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY"),
}


def get_setting(key: str, default: str = "") -> str:
    init_db()
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    init_db()
    with get_conn() as conn:
        updated = conn.execute(
            "UPDATE settings SET value = ? WHERE key = ?", (value, key))
        # sqlite/psycopg rowcount via cursor is not uniform here; check existence
        exists = conn.execute("SELECT id FROM settings WHERE key = ?", (key,)).fetchone()
        if exists is None:
            conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (key, value))


def storage_provider() -> str:
    provider = get_setting("storage_provider", "database")
    return provider if provider in STORAGE_PROVIDERS else "database"


def provider_missing_env(provider: str) -> list:
    return [name for name in _PROVIDER_ENV.get(provider, ())
            if not os.environ.get(name, "").strip()]


def _cloudinary_signature(params: dict, secret: str) -> str:
    to_sign = "&".join(f"{k}={params[k]}" for k in sorted(params))
    return hashlib.sha1((to_sign + secret).encode()).hexdigest()


def cloudinary_upload(data: bytes, mime: str, filename: str) -> tuple:
    """Signed Cloudinary upload (audio uses resource_type=video). Returns (url, public_id)."""
    cloud = os.environ["CLOUDINARY_CLOUD_NAME"].strip()
    api_key = os.environ["CLOUDINARY_API_KEY"].strip()
    secret = os.environ["CLOUDINARY_API_SECRET"].strip()
    timestamp = int(time.time())
    params = {"folder": "kpelle-recordings", "timestamp": timestamp}
    resp = httpx.post(
        f"https://api.cloudinary.com/v1_1/{cloud}/video/upload",
        files={"file": (filename or "recording", data, mime)},
        data={**params, "api_key": api_key,
              "signature": _cloudinary_signature(params, secret)},
        timeout=30,
    )
    resp.raise_for_status()
    body = resp.json()
    return body["secure_url"], body["public_id"]


def cloudinary_delete(public_id: str) -> None:
    cloud = os.environ["CLOUDINARY_CLOUD_NAME"].strip()
    api_key = os.environ["CLOUDINARY_API_KEY"].strip()
    secret = os.environ["CLOUDINARY_API_SECRET"].strip()
    timestamp = int(time.time())
    params = {"public_id": public_id, "timestamp": timestamp}
    resp = httpx.post(
        f"https://api.cloudinary.com/v1_1/{cloud}/video/destroy",
        data={**params, "api_key": api_key,
              "signature": _cloudinary_signature(params, secret)},
        timeout=30,
    )
    resp.raise_for_status()


def s3_signed_headers(method: str, url: str, body: bytes, content_type: str = "",
                      region: str | None = None, access_key: str | None = None,
                      secret_key: str | None = None,
                      now: datetime | None = None) -> dict:
    """AWS Signature Version 4 headers, stdlib only (works for R2/S3/Supabase)."""
    region = region or os.environ.get("S3_REGION", "auto").strip() or "auto"
    access_key = access_key or os.environ["S3_ACCESS_KEY_ID"].strip()
    secret_key = secret_key or os.environ["S3_SECRET_ACCESS_KEY"].strip()
    now = now or datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    parsed = urlparse(url)
    payload_hash = hashlib.sha256(body).hexdigest()
    headers = {"host": parsed.netloc, "x-amz-content-sha256": payload_hash,
               "x-amz-date": amz_date}
    if content_type:
        headers["content-type"] = content_type
    signed = ";".join(sorted(headers))
    canonical_headers = "".join(f"{k}:{headers[k].strip()}\n" for k in sorted(headers))
    canonical_request = "\n".join([
        method, parsed.path or "/", parsed.query, canonical_headers, signed, payload_hash])
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256", amz_date, scope,
        hashlib.sha256(canonical_request.encode()).hexdigest()])

    def _hmac(key, msg):
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    signing_key = _hmac(_hmac(_hmac(_hmac(
        ("AWS4" + secret_key).encode(), date_stamp), region), "s3"), "aws4_request")
    signature = hmac.new(signing_key, string_to_sign.encode(), hashlib.sha256).hexdigest()
    return {**headers, "Authorization": (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed}, Signature={signature}")}


def _s3_object_url(key: str) -> str:
    endpoint = os.environ["S3_ENDPOINT"].strip().rstrip("/")
    bucket = os.environ["S3_BUCKET"].strip()
    return f"{endpoint}/{bucket}/{quote(key)}"


def s3_upload(data: bytes, mime: str, phrase_id: int, ext: str) -> tuple:
    """PUT to S3-compatible storage. Returns (public_url, object_key)."""
    key = f"kpelle-recordings/{phrase_id}/{uuid.uuid4().hex}{ext}"
    url = _s3_object_url(key)
    headers = s3_signed_headers("PUT", url, data, content_type=mime)
    resp = httpx.put(url, content=data, headers=headers, timeout=30)
    resp.raise_for_status()
    public_base = os.environ.get("S3_PUBLIC_BASE_URL", "").strip().rstrip("/")
    public_url = f"{public_base}/{quote(key)}" if public_base else url
    return public_url, key


def s3_delete(key: str) -> None:
    url = _s3_object_url(key)
    headers = s3_signed_headers("DELETE", url, b"")
    resp = httpx.delete(url, headers=headers, timeout=30)
    resp.raise_for_status()


@app.get("/admin/settings", response_class=HTMLResponse)
def admin_settings(request: Request):
    """Admin only: app name/locale and where new voice recordings are stored."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if not user["is_admin"]:
        return HTMLResponse("Forbidden: admin only", status_code=403)
    init_db()
    current = storage_provider()
    with get_conn() as conn:
        counts = {r["storage_provider"]: r["c"] for r in conn.execute(
            "SELECT storage_provider, COUNT(*) AS c FROM recordings "
            "GROUP BY storage_provider").fetchall()}
        total_bytes = conn.execute(
            "SELECT COALESCE(SUM(size_bytes), 0) AS b FROM recordings").fetchone()["b"]
    labels = {
        "database": ("Database (Neon PostgreSQL)",
                     "Audio stored in the database. Simplest, included in backups, "
                     "uses Neon free storage (1 GB per project). Recommended now."),
        "cloudinary": ("Cloudinary",
                       "Audio uploaded to your Cloudinary account (free tier available). "
                       "Needs CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, "
                       "CLOUDINARY_API_SECRET in the environment."),
        "s3": ("S3-compatible (Cloudflare R2 / AWS S3 / Supabase Storage)",
               "Audio stored in your bucket. R2 gives 10 GB free with free downloads. "
               "Needs S3_ENDPOINT, S3_BUCKET, S3_ACCESS_KEY_ID, "
               "S3_SECRET_ACCESS_KEY (optional S3_REGION, S3_PUBLIC_BASE_URL)."),
    }
    options = ""
    for provider in STORAGE_PROVIDERS:
        missing = provider_missing_env(provider)
        status = ("configured" if not missing
                  else "not configured — set " + ", ".join(missing))
        title, desc = labels[provider]
        options += f"""<label class="storage-option">
<input type="radio" name="storage_provider" value="{provider}"
{" checked" if provider == current else ""}>
<span><strong>{title}</strong>
<span class="storage-status">{status} · {counts.get(provider, 0)} recording(s)</span>
<span class="storage-desc">{desc}</span></span></label>"""
    cfg = app_settings()
    preset_options = "".join(
        f'<option value="{loc}"{" selected" if cfg["locale"] == loc else ""}>{loc}</option>'
        for loc in LOCALE_PRESETS)
    custom_value = "" if cfg["locale"] in LOCALE_PRESETS else cfg["locale"]
    today = format_date(datetime.now(timezone.utc), cfg["locale"])
    identity_form = f"""<h2>Application name &amp; locale</h2>
<p class="auth-sub">These apply immediately on every page. The name appears in
the header, footer, page titles, and homepage. The locale sets the page
language, how dates are written (today: <strong>{today}</strong>), and the
language your browser listens and speaks with on the translator.</p>
<form method="post" action="/admin/settings/app">
<label>Application name<input name="app_name" maxlength="60" required
 value="{html.escape(cfg["app_name"], quote=True)}"></label>
<label>Tagline (footer)<input name="tagline" maxlength="120"
 value="{html.escape(cfg["tagline"], quote=True)}"></label>
<label>Locale<select name="locale_preset">{preset_options}</select></label>
<label>Custom locale (optional, overrides the list)
<input name="locale_custom" maxlength="35" placeholder="e.g. en-LR, fr-CI, pt-BR"
 value="{html.escape(custom_value, quote=True)}"></label>
<button class="btn" type="submit">Save name &amp; locale</button></form>
<hr>
<h2>Voice storage</h2>"""
    body = f"""<div class="auth-shell form-shell"><div class="auth-card">
<p class="eyebrow">Admin control</p>
<h1>Admin settings</h1>
{identity_form}
<p class="auth-sub">Choose where <strong>new</strong> recordings are stored.
Existing recordings keep playing from wherever they already are; switching
never moves or breaks them. Secret values are never shown here.</p>
<p class="auth-sub">Current provider: <strong>{current}</strong> ·
{sum(counts.values())} recording(s) · {total_bytes / (1024 * 1024):.2f} MB of audio</p>
<form method="post" action="/admin/settings">
{options}
<button class="btn" type="submit">Save storage choice</button></form>
<p class="auth-alt"><a href="/dashboard">Back to the dashboard</a></p>
</div></div>"""
    return page("Admin settings", body, user)


@app.post("/admin/settings")
def admin_settings_save(request: Request, storage_provider: str = Form(...)):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if not user["is_admin"]:
        return HTMLResponse("Forbidden: admin only", status_code=403)
    if storage_provider not in STORAGE_PROVIDERS:
        return HTMLResponse("Invalid storage provider.", status_code=400)
    set_setting("storage_provider", storage_provider)
    return RedirectResponse("/admin/settings", status_code=303)


@app.post("/admin/settings/app")
def admin_app_settings_save(request: Request, app_name: str = Form(...),
                            tagline: str = Form(""),
                            locale_preset: str = Form(DEFAULT_LOCALE),
                            locale_custom: str = Form("")):
    """Admin only: rename the application and set its locale, effective now."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if not user["is_admin"]:
        return HTMLResponse("Forbidden: admin only", status_code=403)
    name = " ".join(app_name.split())
    if not name or len(name) > 60:
        return HTMLResponse(
            "Application name must be 1-60 characters.", status_code=400)
    tag = " ".join(tagline.split())
    if len(tag) > 120:
        return HTMLResponse("Tagline must be at most 120 characters.",
                            status_code=400)
    locale = normalize_locale(locale_custom.strip() or locale_preset)
    if locale is None:
        return HTMLResponse(
            "Invalid locale. Use a language tag like en-LR, en-US, or fr-FR.",
            status_code=400)
    set_setting("app_name", name)
    set_setting("tagline", tag)
    set_setting("locale", locale)
    app.title = name
    return RedirectResponse("/admin/settings", status_code=303)


# ---------- Recordings + admin transcription control ----------

MAX_AUDIO_BYTES = 3 * 1024 * 1024  # 3 MB per clip
_AUDIO_TYPES = {
    "audio/webm": "audio/webm", "audio/mpeg": "audio/mpeg", "audio/mp3": "audio/mpeg",
    "audio/wav": "audio/wav", "audio/x-wav": "audio/wav", "audio/wave": "audio/wav",
    "audio/ogg": "audio/ogg", "audio/mp4": "audio/mp4", "audio/x-m4a": "audio/mp4",
    "audio/m4a": "audio/mp4",
}
_AUDIO_EXTS = {".webm": "audio/webm", ".mp3": "audio/mpeg", ".wav": "audio/wav",
               ".ogg": "audio/ogg", ".m4a": "audio/mp4", ".mp4": "audio/mp4"}


def _audio_mime(upload: UploadFile) -> str | None:
    ct = (upload.content_type or "").split(";")[0].strip().lower()
    if ct in _AUDIO_TYPES:
        return _AUDIO_TYPES[ct]
    ext = Path(upload.filename or "").suffix.lower()
    return _AUDIO_EXTS.get(ext)


@app.post("/phrases/{phrase_id}/recordings")
async def upload_recording(request: Request, phrase_id: int,
                           audio: UploadFile = File(...),
                           speaker_name: str = Form(...),
                           consent: str = Form("")):
    """Contributor/admin: attach a consented native-voice recording to a phrase.

    Stored wherever the admin chose at /admin/settings: database (default),
    Cloudinary, or S3-compatible storage. No silent fallback: if the chosen
    provider is not configured, the upload fails with instructions.
    """
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if consent.lower() not in ("true", "on", "yes", "1"):
        return HTMLResponse("Speaker consent is required.", status_code=400)
    if not speaker_name.strip():
        return HTMLResponse("Speaker name is required.", status_code=400)
    mime = _audio_mime(audio)
    if mime is None:
        return HTMLResponse(
            "Unsupported audio type. Use webm, mp3, wav, ogg, or m4a.", status_code=400)
    data = await audio.read()
    if not data:
        return HTMLResponse("Audio file is empty.", status_code=400)
    if len(data) > MAX_AUDIO_BYTES:
        return HTMLResponse("Recording is larger than 3 MB.", status_code=413)
    init_db()
    with get_conn() as conn:
        phrase = conn.execute("SELECT id FROM phrases WHERE id = ?", (phrase_id,)).fetchone()
    if phrase is None:
        return HTMLResponse("Phrase not found.", status_code=404)
    provider = storage_provider()
    missing = provider_missing_env(provider)
    if missing:
        return HTMLResponse(
            f"Voice storage is set to '{provider}' but it is not configured. "
            f"Admin: set {', '.join(missing)} in the environment (Render → "
            "Environment), or choose Database at /admin/settings.",
            status_code=400)
    audio_blob, external_url, external_id = None, None, None
    try:
        if provider == "database":
            audio_blob = data
        elif provider == "cloudinary":
            external_url, external_id = cloudinary_upload(
                data, mime, audio.filename or "recording")
        else:  # s3
            ext = Path(audio.filename or "").suffix.lower() or ".webm"
            external_url, external_id = s3_upload(data, mime, phrase_id, ext)
    except Exception as exc:  # provider unreachable/rejected: store nothing
        return HTMLResponse(
            f"Upload to {provider} failed ({type(exc).__name__}). "
            "Nothing was saved; check the storage credentials and try again.",
            status_code=502)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO recordings (phrase_id, speaker_name, consent, mime_type, audio, "
            "storage_provider, external_url, external_id, size_bytes, created_by) "
            "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?)",
            (phrase_id, speaker_name.strip(), mime, audio_blob, provider,
             external_url, external_id, len(data), user["username"]),
        )
    return RedirectResponse("/dashboard", status_code=303)


@app.get("/recordings/{recording_id}/audio")
def recording_audio(recording_id: int):
    """Public playback of a consented recording."""
    init_db()
    with get_conn() as conn:
        rec = conn.execute(
            "SELECT mime_type, audio, storage_provider, external_url "
            "FROM recordings WHERE id = ?", (recording_id,)
        ).fetchone()
    if rec is None:
        return HTMLResponse("Recording not found.", status_code=404)
    if rec["storage_provider"] != "database" and rec["external_url"]:
        return RedirectResponse(rec["external_url"], status_code=307)
    if rec["audio"] is None:
        return HTMLResponse("Recording audio is missing.", status_code=404)
    return Response(content=bytes(rec["audio"]), media_type=rec["mime_type"],
                    headers={"Cache-Control": "public, max-age=86400"})


@app.post("/recordings/{recording_id}/delete")
def delete_recording(request: Request, recording_id: int):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if not user["is_admin"]:
        return HTMLResponse("Forbidden: admin only", status_code=403)
    init_db()
    with get_conn() as conn:
        rec = conn.execute(
            "SELECT storage_provider, external_id FROM recordings WHERE id = ?",
            (recording_id,)).fetchone()
    if rec is not None and rec["external_id"]:
        try:  # best-effort remote delete; local row is removed regardless
            if rec["storage_provider"] == "cloudinary":
                cloudinary_delete(rec["external_id"])
            elif rec["storage_provider"] == "s3":
                s3_delete(rec["external_id"])
        except Exception as exc:
            print(f"remote delete failed for recording {recording_id}: {exc!r}")
    with get_conn() as conn:
        conn.execute("DELETE FROM recordings WHERE id = ?", (recording_id,))
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/phrases/{phrase_id}/edit")
def edit_phrase(request: Request, phrase_id: int, english: str = Form(...),
                kpelle: str = Form(...), phonetic: str = Form(""),
                category: str = Form("greetings"), status: str = Form("checked")):
    """Admin transcription control: edits take effect immediately everywhere."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if not user["is_admin"]:
        return HTMLResponse("Forbidden: admin only", status_code=403)
    if status not in ("checked", "pending"):
        return HTMLResponse("Invalid status.", status_code=400)
    with get_conn() as conn:
        conn.execute(
            "UPDATE phrases SET english = ?, kpelle = ?, phonetic = ?, category = ?, "
            "status = ?, checked_by = CASE WHEN ? = 'checked' THEN ? ELSE checked_by END "
            "WHERE id = ?",
            (english.strip(), kpelle.strip(), phonetic.strip(), category,
             status, status, user["username"], phrase_id),
        )
    return RedirectResponse("/dashboard", status_code=303)


# ---------- API + Webhook ----------

class PhraseSubmission(BaseModel):
    english: str
    kpelle: str
    category: str = "greetings"
    submitted_by: str = "webhook"


@app.get("/api/phrases")
def api_phrases(q: str = ""):
    init_db()
    with get_conn() as conn:
        if q:
            like = f"%{q}%"
            rows = conn.execute(
                f"SELECT * FROM phrases WHERE english {LIKE} ? OR kpelle {LIKE} ? ORDER BY id", (like, like)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM phrases ORDER BY id").fetchall()
    return {"count": len(rows), "phrases": [dict(r) for r in rows]}


@app.post("/webhooks/phrase-submission")
def webhook_phrase_submission(payload: PhraseSubmission, request: Request):
    """Webhook: external systems (WhatsApp bots, forms, partners) submit phrases.

    Stores the phrase as 'pending' for Samuel to check, and logs the raw
    event in webhook_events. When WEBHOOK_SECRET is set (Render generates it
    automatically), callers must send it in the X-Webhook-Secret header.
    """
    secret = os.environ.get("WEBHOOK_SECRET", "")
    if secret and not hmac.compare_digest(request.headers.get("x-webhook-secret", ""), secret):
        return JSONResponse({"ok": False, "error": "invalid webhook secret"}, status_code=401)
    init_db()
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO phrases (english, kpelle, category, status, submitted_by) "
            "VALUES (?, ?, ?, 'pending', ?)",
            (payload.english.strip(), payload.kpelle.strip(), payload.category, payload.submitted_by),
        )
        phrase_id = cur.lastrowid
        conn.execute(
            "INSERT INTO webhook_events (event_type, payload) VALUES (?, ?)",
            ("phrase-submission", json.dumps(payload.model_dump())),
        )
    return JSONResponse(
        {"ok": True, "phrase_id": phrase_id, "status": "pending"}, status_code=201
    )


@app.get("/api/webhook-events")
def api_webhook_events():
    init_db()
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM webhook_events ORDER BY id DESC").fetchall()
    return {"count": len(rows), "events": [dict(r) for r in rows]}


@app.get("/health")
def health():
    return {"ok": True, "app": app_settings()["app_name"], "locale": app_settings()["locale"],
            "database": "postgresql" if IS_POSTGRES else "sqlite"}
