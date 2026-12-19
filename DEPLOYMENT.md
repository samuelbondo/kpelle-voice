# Deployment Guide — Kpelle Phrase Collector

Owner: Samuel Bondo (personal project). Decision (19 Dec 2026): **GitHub** for
code, **Render** for the app, **Neon PostgreSQL** for the database. No Vercel.
Everything is automatic after a one-time account connection: every push to
`main` runs tests on GitHub and auto-deploys on Render. Samuel does nothing
manually after setup.

## Architecture

```
Samuel pushes code
      │
      ▼
GitHub repo (kpelle-phrase-collector)
      ├── GitHub Actions: runs pytest automatically on every push / PR
      └── Render (connected once): builds + deploys automatically on push
                │
                ▼
        FastAPI app on Render  ──DATABASE_URL──►  Neon PostgreSQL
        (uvicorn, $PORT)                          (users, phrases,
                                                   webhook_events)
```

- On startup the app **automatically** creates its tables and seeds Samuel's
  7 checked phrases, only if the tables are empty. (A demo admin is
  seeded for local runs only — never on a hosted deployment.)
  No manual migration step, ever.
- Locally (no `DATABASE_URL`) the app uses a local SQLite file instead.
- ⚠️ Do **not** use Render's free PostgreSQL: it expires 30 days after
  creation and the data is deleted after a 14-day grace period. That is why
  the database lives on Neon (free tier, no 30-day expiry).

## One-time setup (Samuel, ~15 minutes, click by click)

### Step 1 — GitHub: create the repository and push

1. Go to https://github.com and log in (create an account first if needed).
2. Click the **+** at top right → **New repository**.
3. Repository name: `kpelle-phrase-collector`. Visibility: **Public** (Samuel's decision, 19 Dec 2026 — open for
   contributions; the repo contains no real secrets, see CREDENTIALS.md). Do **not** tick "Add a README" or ".gitignore"
   (this project already has them; adding them causes push conflicts).
4. Click **Create repository**. GitHub shows push commands; in a terminal:

```bash
cd kpelle-phrase-collector
git remote add origin https://github.com/<your-username>/kpelle-phrase-collector.git
git branch -M main
git push -u origin main
```

5. Open the repo on GitHub and click the **Actions** tab: the "Tests"
   workflow runs automatically. Wait for the green tick.

### Step 2 — Neon: create the PostgreSQL database

1. Go to https://neon.tech → **Sign up** (use "Continue with GitHub" for
   the fastest path).
2. Click **Create project**. Name: `kpelle-phrase-collector`. Region: pick
   the one closest to your users (e.g. EU or US East). Postgres version:
   default. Click **Create project**.
3. Neon shows a **connection string** like:
   `postgresql://user:password@ep-xxxx.aws.neon.tech/neondb?sslmode=require`
   Click **Copy**. Keep it private — it contains the database password.
   (If you lose it: Neon dashboard → your project → **Connect** → copy again.)

### Step 3 — Render: connect the repo (auto-deploy from now on)

1. Go to https://render.com → **Get Started** → sign up / log in **with
   GitHub** (this lets Render see your repositories).
2. Click **New +** (top right) → **Blueprint**.
3. Select the `kpelle-phrase-collector` repository → **Connect**.
4. Render reads `render.yaml` from the repo and shows the web service it
   will create. It asks for the `DATABASE_URL` value: **paste the Neon
   connection string** from Step 2.
   `SESSION_SECRET` and `WEBHOOK_SECRET` are generated automatically.
5. Click **Apply** / **Deploy Blueprint**. Render installs dependencies,
   starts the app, and gives you a public URL like
   `https://kpelle-phrase-collector.onrender.com`.
6. Open the URL: you should see the home page with the checked phrases.
   Open `<your-url>/health` — it must say `"database": "postgresql"`.
7. **Set your real admin before sharing the link** (see CREDENTIALS.md):
   Render → service → **Environment** → add `ADMIN_USERNAME` (e.g. `samuel`)
   and `ADMIN_PASSWORD` (your own long password) → save. Render redeploys
   automatically and the app creates/updates that admin on startup,
   No demo account is ever seeded on a hosted deployment, so this admin
   is the only way in — set it before sharing the link.

That's the whole manual part. From now on: **push to GitHub → tests run →
Render redeploys automatically.** Nothing else to click.

### Step 4 (optional) — Custom domain

If Samuel later wants a personal domain for this project:

1. In Render: your service → **Settings** → **Custom Domains** →
   **Add Custom Domain** → enter your domain or subdomain → **Save**.
   Render shows a CNAME target like `kpelle-phrase-collector.onrender.com`.
2. At your domain registrar / DNS host, add a **CNAME** record pointing
   your subdomain at the target Render showed, TTL default.
3. Back in Render, wait for the domain to show **Verified** (minutes to a
   few hours). HTTPS certificate is issued automatically and free.

## Environment variables

| Variable | Where set | Purpose |
|---|---|---|
| `DATABASE_URL` | Samuel pastes Neon string into Render | PostgreSQL connection. Unset locally = SQLite. |
| `SESSION_SECRET` | Render generates automatically | Signs login session cookies. |
| `WEBHOOK_SECRET` | Render generates automatically | Callers must send it as `X-Webhook-Secret` header. Find it in Render → service → **Environment**. |
| `PORT` | Render sets automatically | Port uvicorn binds (`0.0.0.0:$PORT`). |
| `PYTHON_VERSION` | `render.yaml` (3.12.3) | Python version on Render. |
| `KPELLE_DB` | Optional, local only | SQLite file path for local runs. |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | Samuel sets in Render dashboard | Real admin account, created/updated automatically on startup. See CREDENTIALS.md. |
| `COOKIE_SECURE` | `render.yaml` (`1`) | Session cookie only sent over HTTPS. |

Secrets live only in Render/Neon dashboards, never in git (`.env` is
git-ignored; `.env.example` is just a template).

## Local run

```bash
cd kpelle-phrase-collector
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
# open http://127.0.0.1:8000  (SQLite database, seeded automatically)
```

To test against Postgres locally, set `DATABASE_URL` to a Neon dev-branch
connection string before starting uvicorn.

## Tests (automatic + local)

GitHub Actions (`.github/workflows/tests.yml`) runs the full pytest suite
on every push and pull request. Locally:

```bash
source venv/bin/activate
python -m pytest tests/ -v
```

## Webhook usage

External systems (WhatsApp bot, form, partner app) submit phrases for
Samuel to check. The phrase is stored as `pending` and the raw event is
logged in `webhook_events`.

```bash
curl -X POST https://kpelle-phrase-collector.onrender.com/webhooks/phrase-submission \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Secret: <value from Render Environment tab>" \
  -d '{"english":"I am from Liberia","kpelle":"<kpelle here>","category":"greetings","submitted_by":"whatsapp-bot"}'
```

Response `201`: `{"ok": true, "phrase_id": 8, "status": "pending"}`.
Missing or wrong secret → `401`. Never share the secret publicly; rotate it
in Render → Environment if it leaks (redeploy happens automatically).

## Accounts & credentials

All accounts, how to set/change the real admin, create
users, and where every secret lives: **[CREDENTIALS.md](CREDENTIALS.md)**.
Admins approve pending phrases from the dashboard (Approve button);
normal users register at `/register` and submit phrases as `pending`.

## Backup / export

- Neon keeps point-in-time restore on its plans; also export regularly:
  Neon dashboard → project → **Tables** / SQL editor, or with `psql`:
  `pg_dump "<DATABASE_URL>" > kpelle-backup.sql`
- Phrase export anytime via the API: `GET /api/phrases` returns JSON.
- Code backup is the GitHub repo itself.

## Troubleshooting

- **First page load is slow (~1 minute):** Render free services sleep after
  15 minutes without traffic and wake on the next request. Normal on free
  tier; upgrade the Render instance to remove sleeping.
- **`/health` says `"database": "sqlite"` on Render:** `DATABASE_URL` was
  not pasted. Render → service → **Environment** → add it → redeploy.
- **Database connection errors:** check the Neon string is complete
  (includes `?sslmode=require`) and the Neon project is not deleted/paused
  beyond its free limits.
- **Webhook returns 401:** the `X-Webhook-Secret` header is missing or does
  not match Render's `WEBHOOK_SECRET` value.
- **Deploy failed:** Render → service → **Logs** shows the build/start
  error; GitHub **Actions** tab shows test failures. Fix, push, and both
  rerun automatically.
- **Do not** create Render's free PostgreSQL for this project (30-day
  expiry, data deleted). Neon is the database.

## Voice recordings + admin control

- Admins fully control the system from the dashboard: approve phrases, edit
  any transcription (English, Kpelle, phonetic, category, status), add and
  delete voice recordings. Contributors can upload or browser-record a
  voice for a phrase; speaker name and recorded consent are required.
- Everything is dynamic: homepage hero, example chips, stats, translator
  results, dashboard, and collection all read from the database on every
  request. Admin edits and new recordings take effect immediately, with no
  redeploy.
- Recording audio (max 3 MB per clip; webm/mp3/wav/ogg/m4a). Playback is
  public at `/recordings/{id}/audio`; the translator plays the real
  recording before any device voice.

## App name & locale (admin-controlled)

At **`/admin/settings`** the admin can rename the application (default
"Kpelle Voice"), change the footer tagline, and set the locale (default
`en-LR`; presets en-LR / en-US / en-GB / fr-FR or a custom BCP-47 tag such
as `fr-CI`). Changes are stored in the database and apply immediately on
every page — header, footer, titles, homepage, page language, date
formatting, and browser speech recognition / device speech language. No
redeploy or environment variable is needed.

## Voice storage options (admin-controlled)

The admin chooses where **new** recordings are stored at
**`/admin/settings`** (login as admin → Settings). Switching affects new
uploads only; existing recordings keep playing from wherever they are, and
the settings page shows recording counts per provider and total audio MB.
Secret values are never displayed. If the chosen provider is not
configured, uploads fail with a message naming the missing variables —
there is no silent fallback.

| Provider | Env vars to set (Render → Environment) | Where to get them | Free tier |
|---|---|---|---|
| **Database** (default) | none | Neon `BYTEA` in production; included in DB backups | Neon 1 GB/project |
| **Cloudinary** | `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET` | cloudinary.com → sign up → Dashboard shows cloud name, API key, API secret | Free plan available |
| **S3-compatible** (Cloudflare R2 / AWS S3 / Supabase Storage) | `S3_ENDPOINT`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`; optional `S3_REGION` (default `auto`), `S3_PUBLIC_BASE_URL` | R2: Cloudflare dashboard → R2 → create bucket → Manage API tokens. Endpoint is `https://<account-id>.r2.cloudflarestorage.com`; public base URL is the bucket's public/custom domain if enabled | R2: 10 GB free, free downloads |

**Recommendation:** stay on **Database** now — simplest, backed up with
Neon, and hundreds of short clips use only a few MB. Move to **Cloudflare
R2** at scale (thousands of recordings / hundreds of MB): set the `S3_*`
vars, then switch the provider in `/admin/settings`. No code change or
redeploy is needed to switch; old database recordings keep working.
