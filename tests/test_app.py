import os
import tempfile

# Use a throwaway database for tests, set before importing the app.
_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["KPELLE_DB"] = _tmp.name
os.environ.pop("DATABASE_URL", None)  # tests always run on local SQLite
os.environ["WEBHOOK_SECRET"] = "test-webhook-secret"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)


def test_home_is_translator_first_not_a_phrase_list():
    r = client.get("/")
    assert r.status_code == 200
    assert "Kpelle Voice" in r.text
    assert "Ba tua" in r.text
    # translator panel: direction toggle, input, mic, speaker, example chips
    assert 'id="tr-input"' in r.text
    assert 'id="dir-en-kp"' in r.text and 'id="dir-kp-en"' in r.text
    assert 'id="tr-mic"' in r.text and 'id="tr-speak"' in r.text
    assert "example-chip" in r.text
    # the full phrase list must NOT crowd the homepage
    assert "nyun fai na" not in r.text
    assert "ku mehn nee" not in r.text
    assert "nla wa Samuel Bondo" not in r.text


def test_collection_page_lists_checked_phrases():
    r = client.get("/collection")
    assert r.status_code == 200
    assert "Ba tua" in r.text
    assert "ee sha" in r.text
    assert "nyun fai na" in r.text


def test_translate_english_to_kpelle():
    r = client.get("/api/translate", params={"q": "hello", "direction": "en-kp"})
    assert r.status_code == 200
    data = r.json()
    assert data["found"] is True
    assert data["result"] == "Ba tua"
    assert data["category"] == "greetings"
    assert data["checked_by"] == "Samuel Bondo"
    # punctuation / case / contraction normalization
    r = client.get("/api/translate", params={"q": "HOW ARE YOU", "direction": "en-kp"})
    assert r.json()["result"] == "ku mehn nee"
    r = client.get("/api/translate", params={"q": "I'm good", "direction": "en-kp"})
    assert r.json()["result"] == "nyun fai na"


def test_translate_kpelle_to_english():
    r = client.get("/api/translate", params={"q": "ee sha", "direction": "kp-en"})
    assert r.status_code == 200
    data = r.json()
    assert data["found"] is True
    assert data["result"] == "Thank you"
    assert data["checked_by"] == "Samuel Bondo"


def test_translate_not_found_is_honest():
    r = client.get("/api/translate",
                   params={"q": "quantum helicopter banana", "direction": "en-kp"})
    assert r.status_code == 200
    data = r.json()
    assert data["found"] is False
    assert data["result"] is None
    assert "do not guess" in data["message"]


def test_translate_never_returns_pending_phrases():
    r = client.post("/webhooks/phrase-submission",
                    headers={"X-Webhook-Secret": "test-webhook-secret"},
                    json={"english": "Pending only phrase",
                          "kpelle": "pending-only-kpelle",
                          "submitted_by": "pytest"})
    assert r.status_code == 201
    r = client.get("/api/translate",
                   params={"q": "Pending only phrase", "direction": "en-kp"})
    assert r.json()["found"] is False
    r = client.get("/api/translate",
                   params={"q": "pending-only-kpelle", "direction": "kp-en"})
    assert r.json()["found"] is False


def test_dashboard_requires_login():
    fresh = TestClient(app)
    r = fresh.get("/dashboard", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_register_login_and_add_phrase():
    c = TestClient(app)
    r = c.post("/register", data={"username": "tester", "password": "secret123"},
               follow_redirects=False)
    assert r.status_code == 303
    assert "kpelle_session" in r.headers.get("set-cookie", "")

    r = c.get("/dashboard")
    assert r.status_code == 200
    assert "tester" in r.text

    r = c.post("/phrases/new",
               data={"english": "Where are you from?", "kpelle": "test-phrase-xyz",
                     "category": "greetings"},
               follow_redirects=False)
    assert r.status_code == 303

    r = c.get("/dashboard", params={"q": "test-phrase-xyz"})
    assert r.status_code == 200
    assert "Where are you from?" in r.text


def test_demo_login():
    c = TestClient(app)
    r = c.post("/login", data={"username": "samuel", "password": "kpelle-demo"},
               follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/dashboard"


def test_webhook_creates_pending_phrase_and_event():
    r = client.post("/webhooks/phrase-submission",
                    headers={"X-Webhook-Secret": "test-webhook-secret"}, json={
        "english": "I am from Liberia",
        "kpelle": "webhook-test-phrase",
        "category": "greetings",
        "submitted_by": "pytest",
    })
    assert r.status_code == 201
    body = r.json()
    assert body["ok"] is True
    assert body["status"] == "pending"

    r = client.get("/api/phrases", params={"q": "webhook-test-phrase"})
    assert r.status_code == 200
    phrases = r.json()["phrases"]
    assert len(phrases) == 1
    assert phrases[0]["status"] == "pending"
    assert phrases[0]["submitted_by"] == "pytest"

    r = client.get("/api/webhook-events")
    assert r.status_code == 200
    events = r.json()["events"]
    assert any("webhook-test-phrase" in e["payload"] for e in events)


def test_api_lists_seed_phrases():
    r = client.get("/api/phrases")
    assert r.status_code == 200
    data = r.json()
    assert data["count"] >= 7
    kpelle = [p["kpelle"] for p in data["phrases"]]
    assert "ku mehn nee" in kpelle
    assert "nyun fai na" in kpelle


def test_webhook_rejects_missing_or_wrong_secret():
    payload = {"english": "Nope", "kpelle": "should-not-save", "submitted_by": "pytest"}
    r = client.post("/webhooks/phrase-submission", json=payload)
    assert r.status_code == 401
    r = client.post("/webhooks/phrase-submission", json=payload,
                    headers={"X-Webhook-Secret": "wrong-secret"})
    assert r.status_code == 401
    r = client.get("/api/phrases", params={"q": "should-not-save"})
    assert r.json()["count"] == 0


def test_health_reports_sqlite_locally():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "app": "Kpelle Voice", "locale": "en-LR",
                        "database": "sqlite"}


def test_database_url_scheme_normalization(monkeypatch):
    from app.main import database_url
    monkeypatch.setenv("DATABASE_URL", "postgres://user:pass@host/db?sslmode=require")
    assert database_url() == "postgresql://user:pass@host/db?sslmode=require"
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@host/db")
    assert database_url() == "postgresql://user:pass@host/db"
    monkeypatch.delenv("DATABASE_URL")
    assert database_url() == ""


def test_weak_password_rejected():
    c = TestClient(app)
    r = c.post("/register", data={"username": "weakling", "password": "short"})
    assert r.status_code == 200
    assert "at least" in r.text and "8 characters" in r.text
    r = c.get("/dashboard", follow_redirects=False)
    assert r.status_code == 303  # not logged in


def test_security_headers_present():
    r = client.get("/")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "referrer-policy" in r.headers


def test_login_rate_limiting():
    c = TestClient(app)
    for _ in range(5):
        r = c.post("/login", data={"username": "ratelimit-victim", "password": "wrong-pass"})
        assert r.status_code == 200
    r = c.post("/login", data={"username": "ratelimit-victim", "password": "wrong-pass"})
    assert r.status_code == 429


def test_admin_approves_pending_phrase_and_non_admin_cannot():
    # webhook creates a pending phrase
    r = client.post("/webhooks/phrase-submission",
                    headers={"X-Webhook-Secret": "test-webhook-secret"},
                    json={"english": "Approve me", "kpelle": "approve-me-phrase",
                          "submitted_by": "pytest"})
    assert r.status_code == 201
    phrase_id = r.json()["phrase_id"]

    # regular user cannot approve
    c = TestClient(app)
    c.post("/register", data={"username": "regular-user", "password": "secret123"},
           follow_redirects=False)
    r = c.post(f"/phrases/{phrase_id}/approve", follow_redirects=False)
    assert r.status_code == 403

    # demo admin (samuel) can approve
    admin = TestClient(app)
    r = admin.post("/login", data={"username": "samuel", "password": "kpelle-demo"},
                   follow_redirects=False)
    assert r.status_code == 303
    r = admin.get("/dashboard", params={"q": "approve-me-phrase"})
    assert "Approve" in r.text  # approve button visible to admin
    r = admin.post(f"/phrases/{phrase_id}/approve", follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/api/phrases", params={"q": "approve-me-phrase"})
    phrase = r.json()["phrases"][0]
    assert phrase["status"] == "checked"
    assert phrase["checked_by"] == "samuel"


def test_admin_seeded_from_env(monkeypatch):
    from app.main import init_db
    monkeypatch.setenv("ADMIN_USERNAME", "realadmin")
    monkeypatch.setenv("ADMIN_PASSWORD", "real-admin-pass-123")
    init_db()
    c = TestClient(app)
    r = c.post("/login", data={"username": "realadmin", "password": "real-admin-pass-123"},
               follow_redirects=False)
    assert r.status_code == 303
    # rotating the env password updates the account on next startup
    monkeypatch.setenv("ADMIN_PASSWORD", "rotated-pass-456")
    init_db()
    c2 = TestClient(app)
    r = c2.post("/login", data={"username": "realadmin", "password": "rotated-pass-456"},
                follow_redirects=False)
    assert r.status_code == 303


def _admin_client():
    admin = TestClient(app)
    r = admin.post("/login", data={"username": "samuel", "password": "kpelle-demo"},
                   follow_redirects=False)
    assert r.status_code == 303
    return admin


def _phrase_id(kpelle):
    r = client.get("/api/phrases", params={"q": kpelle})
    return r.json()["phrases"][0]["id"]


def test_upload_recording_and_public_playback():
    admin = _admin_client()
    pid = _phrase_id("Ba tua")
    audio = b"ID3-fake-mp3-bytes-for-test"
    r = admin.post(f"/phrases/{pid}/recordings",
                   files={"audio": ("ba-tua.mp3", audio, "audio/mpeg")},
                   data={"speaker_name": "Samuel Bondo", "consent": "true"},
                   follow_redirects=False)
    assert r.status_code == 303
    # translator now returns the real recording + phonetic field
    data = client.get("/api/translate", params={"q": "hello", "direction": "en-kp"}).json()
    assert data["result"] == "Ba tua"
    assert data["recording_url"] and data["recording_url"].startswith("/recordings/")
    assert "phonetic" in data
    # public playback with correct content type and bytes
    r = client.get(data["recording_url"])
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/mpeg")
    assert r.content == audio
    # dashboard + collection show the player and speaker
    r = admin.get("/dashboard", params={"q": "Ba tua"})
    assert "Voice: Samuel Bondo" in r.text
    assert "<audio" in r.text
    r = client.get("/collection")
    assert "<audio" in r.text


def test_recording_consent_and_type_and_size_rules():
    admin = _admin_client()
    pid = _phrase_id("ee sha")
    # consent missing -> rejected, nothing stored
    r = admin.post(f"/phrases/{pid}/recordings",
                   files={"audio": ("x.mp3", b"abc", "audio/mpeg")},
                   data={"speaker_name": "No Consent"}, follow_redirects=False)
    assert r.status_code == 400
    # wrong type -> rejected
    r = admin.post(f"/phrases/{pid}/recordings",
                   files={"audio": ("x.txt", b"abc", "text/plain")},
                   data={"speaker_name": "S", "consent": "true"}, follow_redirects=False)
    assert r.status_code == 400
    # oversize (>3 MB) -> rejected
    r = admin.post(f"/phrases/{pid}/recordings",
                   files={"audio": ("big.mp3", b"0" * (3 * 1024 * 1024 + 1), "audio/mpeg")},
                   data={"speaker_name": "S", "consent": "true"}, follow_redirects=False)
    assert r.status_code == 413
    # anonymous upload -> login redirect
    anon = TestClient(app)
    r = anon.post(f"/phrases/{pid}/recordings",
                  files={"audio": ("x.mp3", b"abc", "audio/mpeg")},
                  data={"speaker_name": "S", "consent": "true"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_admin_edit_phrase_phonetic_and_delete_recording():
    admin = _admin_client()
    pid = _phrase_id("Ya ŋwuŋ")
    # non-admin cannot edit or delete
    user = TestClient(app)
    user.post("/register", data={"username": "editor-wannabe", "password": "secret123"},
              follow_redirects=False)
    r = user.post(f"/phrases/{pid}/edit",
                  data={"english": "Hacked", "kpelle": "hacked", "phonetic": "",
                        "category": "greetings", "status": "checked"},
                  follow_redirects=False)
    assert r.status_code == 403
    # admin edits transcription + phonetic; translator reflects it immediately
    r = admin.post(f"/phrases/{pid}/edit",
                   data={"english": "Good morning", "kpelle": "Ya ŋwuŋ",
                         "phonetic": "Ya-wun", "category": "greetings",
                         "status": "checked"}, follow_redirects=False)
    assert r.status_code == 303
    data = client.get("/api/translate",
                      params={"q": "good morning", "direction": "en-kp"}).json()
    assert data["result"] == "Ya ŋwuŋ"
    assert data["phonetic"] == "Ya-wun"
    # upload then delete a recording: non-admin 403, admin succeeds
    r = admin.post(f"/phrases/{pid}/recordings",
                   files={"audio": ("gm.webm", b"webm-bytes", "audio/webm")},
                   data={"speaker_name": "Samuel Bondo", "consent": "true"},
                   follow_redirects=False)
    assert r.status_code == 303
    url = client.get("/api/translate",
                     params={"q": "good morning", "direction": "en-kp"}).json()["recording_url"]
    rec_id = int(url.split("/")[2])
    r = user.post(f"/recordings/{rec_id}/delete", follow_redirects=False)
    assert r.status_code == 403
    assert client.get(url).status_code == 200
    r = admin.post(f"/recordings/{rec_id}/delete", follow_redirects=False)
    assert r.status_code == 303
    assert client.get(url).status_code == 404


def test_newly_approved_phrase_is_immediately_translatable():
    # dynamic system: add -> pending (not translatable) -> approve -> live
    user = TestClient(app)
    user.post("/register", data={"username": "dynamic-user", "password": "secret123"},
              follow_redirects=False)
    r = user.post("/phrases/new",
                  data={"english": "The river is wide today", "kpelle": "dynamic-test-kpelle",
                        "phonetic": "dy-nam-ic", "category": "greetings"},
                  follow_redirects=False)
    assert r.status_code == 303
    data = client.get("/api/translate",
                      params={"q": "The river is wide today", "direction": "en-kp"}).json()
    assert data["found"] is False  # still pending, honestly not served
    pid = _phrase_id("dynamic-test-kpelle")
    admin = _admin_client()
    r = admin.post(f"/phrases/{pid}/approve", follow_redirects=False)
    assert r.status_code == 303
    data = client.get("/api/translate",
                      params={"q": "The river is wide today", "direction": "en-kp"}).json()
    assert data["found"] is True
    assert data["result"] == "dynamic-test-kpelle"
    assert data["phonetic"] == "dy-nam-ic"
    # homepage chips/hero are DB-driven: the new phrase is in the collection
    assert "dynamic-test-kpelle" in client.get("/collection").text


# ---------- Admin-controlled voice storage ----------

class _FakeResponse:
    def __init__(self, json_body=None):
        self._json = json_body or {}

    def raise_for_status(self):
        pass

    def json(self):
        return self._json


def _set_provider(admin, provider):
    r = admin.post("/admin/settings", data={"storage_provider": provider},
                   follow_redirects=False)
    assert r.status_code == 303


def test_settings_page_admin_only_and_provider_switch_persists():
    anon = TestClient(app)
    r = anon.get("/admin/settings", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    user = TestClient(app)
    user.post("/register", data={"username": "settings-wannabe", "password": "secret123"},
              follow_redirects=False)
    assert user.get("/admin/settings").status_code == 403
    assert user.post("/admin/settings", data={"storage_provider": "s3"},
                     follow_redirects=False).status_code == 403
    admin = _admin_client()
    r = admin.get("/admin/settings")
    assert r.status_code == 200
    assert "Voice storage" in r.text
    assert "Cloudinary" in r.text and "Cloudflare R2" in r.text
    assert "recording(s)" in r.text and "MB of audio" in r.text
    _set_provider(admin, "cloudinary")
    r = admin.get("/admin/settings")
    assert "Current provider: <strong>cloudinary</strong>" in r.text
    _set_provider(admin, "database")  # restore for other tests
    assert "Current provider: <strong>database</strong>" in admin.get("/admin/settings").text


def test_unconfigured_provider_upload_fails_clearly(monkeypatch):
    for name in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"):
        monkeypatch.delenv(name, raising=False)
    admin = _admin_client()
    _set_provider(admin, "cloudinary")
    try:
        pid = _phrase_id("ee sha")
        r = admin.post(f"/phrases/{pid}/recordings",
                       files={"audio": ("x.mp3", b"abc", "audio/mpeg")},
                       data={"speaker_name": "S", "consent": "true"},
                       follow_redirects=False)
        assert r.status_code == 400
        assert "CLOUDINARY_CLOUD_NAME" in r.text  # tells admin what to set
        assert "not configured" in r.text
    finally:
        _set_provider(admin, "database")


def test_cloudinary_upload_mocked_stores_url_no_blob_and_redirects(monkeypatch):
    monkeypatch.setenv("CLOUDINARY_CLOUD_NAME", "demo-cloud")
    monkeypatch.setenv("CLOUDINARY_API_KEY", "key123")
    monkeypatch.setenv("CLOUDINARY_API_SECRET", "secret456")
    calls = {}

    def fake_post(url, files=None, data=None, timeout=None):
        calls["url"], calls["data"] = url, data
        return _FakeResponse({
            "secure_url": "https://res.cloudinary.com/demo-cloud/video/upload/kpelle-recordings/x.mp3",
            "public_id": "kpelle-recordings/x"})

    monkeypatch.setattr("app.main.httpx.post", fake_post)
    admin = _admin_client()
    _set_provider(admin, "cloudinary")
    try:
        pid = _phrase_id("ku mehn nee")
        r = admin.post(f"/phrases/{pid}/recordings",
                       files={"audio": ("how.mp3", b"cloudinary-audio", "audio/mpeg")},
                       data={"speaker_name": "Samuel Bondo", "consent": "true"},
                       follow_redirects=False)
        assert r.status_code == 303
        assert calls["url"] == "https://api.cloudinary.com/v1_1/demo-cloud/video/upload"
        assert calls["data"]["folder"] == "kpelle-recordings"
        assert calls["data"]["api_key"] == "key123"
        assert len(calls["data"]["signature"]) == 40  # sha1 hex
        assert "secret456" not in str(calls["data"].values())
        # row stores URL + public_id, no blob; playback redirects (307)
        from app.main import get_conn
        with get_conn() as conn:
            rec = conn.execute(
                "SELECT * FROM recordings WHERE storage_provider='cloudinary' "
                "ORDER BY id DESC").fetchone()
        assert rec["external_id"] == "kpelle-recordings/x"
        assert rec["audio"] is None
        assert rec["size_bytes"] == len(b"cloudinary-audio")
        r = client.get(f"/recordings/{rec['id']}/audio", follow_redirects=False)
        assert r.status_code == 307
        assert r.headers["location"].startswith("https://res.cloudinary.com/")
    finally:
        _set_provider(admin, "database")


def test_s3_sigv4_headers_and_mocked_upload(monkeypatch):
    from datetime import datetime, timezone
    from app.main import s3_signed_headers
    headers = s3_signed_headers(
        "PUT", "https://acct.r2.cloudflarestorage.com/kpelle/kpelle-recordings/1/a.webm",
        b"audio-bytes", content_type="audio/webm", region="auto",
        access_key="AKIDEXAMPLE", secret_key="secret",
        now=datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc))
    assert headers["x-amz-date"] == "20261219T120000Z"
    assert headers["host"] == "acct.r2.cloudflarestorage.com"
    auth = headers["Authorization"]
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20261219/auto/s3/aws4_request")
    assert "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date" in auth
    assert "Signature=" in auth and len(auth.rsplit("=", 1)[1]) == 64

    monkeypatch.setenv("S3_ENDPOINT", "https://acct.r2.cloudflarestorage.com")
    monkeypatch.setenv("S3_BUCKET", "kpelle-voices")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("S3_PUBLIC_BASE_URL", "https://voices.example.com")
    calls = {}

    def fake_put(url, content=None, headers=None, timeout=None):
        calls["url"], calls["headers"] = url, headers
        return _FakeResponse()

    monkeypatch.setattr("app.main.httpx.put", fake_put)
    admin = _admin_client()
    _set_provider(admin, "s3")
    try:
        pid = _phrase_id("nyun fai na")
        r = admin.post(f"/phrases/{pid}/recordings",
                       files={"audio": ("good.webm", b"s3-audio", "audio/webm")},
                       data={"speaker_name": "Samuel Bondo", "consent": "true"},
                       follow_redirects=False)
        assert r.status_code == 303
        assert calls["url"].startswith(
            "https://acct.r2.cloudflarestorage.com/kpelle-voices/kpelle-recordings/")
        assert calls["headers"]["Authorization"].startswith("AWS4-HMAC-SHA256")
        from app.main import get_conn
        with get_conn() as conn:
            rec = conn.execute(
                "SELECT * FROM recordings WHERE storage_provider='s3' "
                "ORDER BY id DESC").fetchone()
        assert rec["audio"] is None
        assert rec["external_url"].startswith("https://voices.example.com/kpelle-recordings/")
        assert rec["external_id"].startswith("kpelle-recordings/")
        r = client.get(f"/recordings/{rec['id']}/audio", follow_redirects=False)
        assert r.status_code == 307
        assert r.headers["location"] == rec["external_url"]
        # admin delete removes row even if remote delete is mocked
        monkeypatch.setattr("app.main.httpx.delete",
                            lambda url, headers=None, timeout=None: _FakeResponse())
        r = admin.post(f"/recordings/{rec['id']}/delete", follow_redirects=False)
        assert r.status_code == 303
        assert client.get(f"/recordings/{rec['id']}/audio",
                          follow_redirects=False).status_code == 404
    finally:
        _set_provider(admin, "database")


def test_demo_seeding_guard_hosted_never_seeds_demo(monkeypatch):
    """Public-repo safety: demo admin seeds locally only, never hosted."""
    from app.main import demo_seeding_allowed
    # local run: no DATABASE_URL, no admin env -> allowed
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    assert demo_seeding_allowed() is True
    # hosted: DATABASE_URL set (Neon/Render) -> never allowed
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@host/db")
    assert demo_seeding_allowed() is False
    # explicit development override
    monkeypatch.setenv("ENV", "development")
    assert demo_seeding_allowed() is True
    monkeypatch.delenv("ENV", raising=False)
    # real admin env set -> demo never seeded, even locally
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ADMIN_USERNAME", "samuel")
    monkeypatch.setenv("ADMIN_PASSWORD", "a-real-strong-password")
    assert demo_seeding_allowed() is False


def test_login_page_demo_note_only_in_local_mode(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    r = client.get("/login")
    assert "Local demo account" in r.text
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@host/db")
    r = client.get("/login")
    assert "demo account" not in r.text.lower()
    assert "kpelle-demo" not in r.text


# ---------- Admin app name + locale settings ----------

def test_app_name_and_locale_defaults():
    r = client.get("/")
    assert '<html lang="en-LR">' in r.text
    assert "Kpelle Voice" in r.text
    assert 'rec.lang = "en-LR"' in r.text
    assert 'utter.lang = "en-LR"' in r.text
    health = client.get("/health").json()
    assert health["app"] == "Kpelle Voice" and health["locale"] == "en-LR"


def test_admin_can_rename_app_and_change_locale_everywhere():
    admin = _admin_client()
    r = admin.get("/admin/settings")
    assert "Application name" in r.text and "Custom locale" in r.text
    try:
        r = admin.post("/admin/settings/app", data={
            "app_name": "Pelle Talk", "tagline": "Our words, checked.",
            "locale_preset": "en-US", "locale_custom": "fr-ci",
        }, follow_redirects=False)
        assert r.status_code == 303
        home = client.get("/").text
        assert '<html lang="fr-CI">' in home          # custom locale, normalized
        assert "<title>Translate · Pelle Talk</title>" in home
        assert '<span class="brand-name">Pelle Talk</span>' in home
        assert '<span class="footer-brand">Pelle Talk</span>' in home
        assert "Our words, checked." in home
        assert "Pelle Talk · a personal language project" in home
        assert 'rec.lang = "fr-CI"' in home
        assert 'utter.lang = "fr-CI"' in home
        assert "Kpelle Voice" not in home
        assert client.get("/health").json()["app"] == "Pelle Talk"
    finally:  # restore defaults for other tests
        admin.post("/admin/settings/app", data={
            "app_name": "Kpelle Voice",
            "tagline": "Keeping Kpelle written, checked, and ready to be heard.",
            "locale_preset": "en-LR", "locale_custom": "",
        }, follow_redirects=False)
    assert '<html lang="en-LR">' in client.get("/").text


def test_app_settings_admin_only_and_invalid_locale_rejected():
    user = TestClient(app)
    user.post("/register", data={"username": "locale-wannabe",
                                "password": "secret123"}, follow_redirects=False)
    assert user.post("/admin/settings/app", data={
        "app_name": "Hacked", "locale_preset": "en-US",
    }, follow_redirects=False).status_code == 403
    anon = TestClient(app)
    r = anon.post("/admin/settings/app", data={
        "app_name": "Hacked", "locale_preset": "en-US"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    admin = _admin_client()
    for bad in ("not a locale!", "e", "en_LR", "123", "english-liberia"):
        r = admin.post("/admin/settings/app", data={
            "app_name": "Kpelle Voice", "locale_preset": "en-LR",
            "locale_custom": bad}, follow_redirects=False)
        assert r.status_code == 400, bad
    r = admin.post("/admin/settings/app", data={
        "app_name": "   ", "locale_preset": "en-LR"}, follow_redirects=False)
    assert r.status_code == 400
    # nothing changed
    assert client.get("/health").json()["app"] == "Kpelle Voice"
