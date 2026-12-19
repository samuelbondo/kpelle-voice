# Kpelle Voice

**English–Kpelle translator with native-checked phrases and real recorded voices.**

Kpelle Voice is a personal open project by **Samuel Bondo**. It collects
Kpelle phrases taught and checked by native speakers, together with real
voice recordings, and serves them through a translator that answers only
from checked phrases. If a phrase has not been checked yet, it says so
honestly — it never invents a translation.

> **Pronunciation:** Kpelle is spelled with a K, but the K is silent.
> It is pronounced **"Pelle"**.

## Screenshots

**Translator homepage** — type or speak English, get the checked Kpelle
phrase with its checker named. No phrase list cluttering the homepage.

![Translator homepage on desktop](docs/screenshots/home-desktop.png)

**On a phone** — the translator comes first, sized for one hand.

<img src="docs/screenshots/home-mobile.png" alt="Translator homepage on mobile" width="320">

**The checked collection** — every published phrase, checked by a native
speaker before it appears.

![Checked phrase collection](docs/screenshots/collection.png)

**Phrase desk (dashboard)** — admins and checkers search, approve pending
phrases, edit transcriptions, and add voice recordings.

![Admin phrase desk dashboard](docs/screenshots/dashboard.png)

**Admin settings** — the admin renames the application, sets its locale,
and chooses where new recordings live: the database, Cloudinary, or
S3-compatible storage.

![Admin settings](docs/screenshots/admin-voice-storage.png)

## Features

- **Translator-first homepage** — translate English → Kpelle or
  Kpelle → English by typing or speaking, with a direction toggle and
  swap button. Answers come only from native-speaker-checked phrases;
  unknown phrases get an honest "not checked yet" with closest matches.
- **Real recorded voices** — phrases can carry native-speaker recordings
  (upload a file or record in the browser). The translator plays the real
  voice first; device speech is only a fallback.
- **Fully dynamic** — homepage, example chips, statistics, translator,
  dashboard, and collection all read from the database on every request.
  Admin edits and new recordings take effect immediately, with no
  redeploy and nothing hard-coded.
- **Admin control** — admins approve pending phrases, edit any
  transcription (English / Kpelle / phonetic / category / status), manage
  recordings, and choose where voices are stored.
- **Custom name & locale** — admin renames the application and sets its
  locale at `/admin/settings` (presets en-LR / en-US / en-GB / fr-FR, or any
  custom language tag). The name updates in the header, footer, page
  titles, and homepage immediately; the locale sets the page language,
  date formatting, and the language the browser listens and speaks with.
- **Voice storage options** — admin chooses at `/admin/settings` where
  new recordings live: the database (default), Cloudinary, or
  S3-compatible storage (Cloudflare R2 / AWS S3 / Supabase Storage).
  Switching affects new uploads only; old recordings keep playing from
  wherever they are.
- **Checked collection** — the full checked phrase list lives at
  `/collection`, kept off the homepage so it stays clean.
- **Accounts & security** — register / login / logout, PBKDF2-hashed
  passwords, signed session cookies, login rate limiting, security
  headers, and a secret-protected webhook for external phrase submissions.
- **API** — `GET /api/translate?q=hello&direction=en-kp` (or `kp-en`),
  `GET /api/phrases`, `GET /health`, and interactive docs at `/docs`.
- **Responsive design** — a printed-phrasebook identity (warm paper,
  deep forest green, ochre, serif Kpelle words) that fits phones,
  tablets, and desktop, with no external fonts or CDN assets.

## How it works

1. Contributors submit phrases; they start as `pending`.
2. A native speaker checks the phrase. An admin approves it, and it
   becomes `checked` with the checker's name attached.
3. Native speakers add voice recordings, always with their name and
   recorded consent.
4. The translator answers from checked phrases only, playing the real
   recording when one exists.

Every phrase, transcription, recording, and setting lives in the
database, so the product grows as the collection grows. The checked
phrases and consented recordings collected here are also the dataset for
future Kpelle speech technology.

## Tech stack

- **FastAPI** (Python) — web app, pages, JSON API, and webhook
- **PostgreSQL on Neon** in production (via `DATABASE_URL`); SQLite for
  local runs. Tables are created and seeded automatically on startup.
- **Render** for hosting, with automatic deploys on every GitHub push
- **GitHub Actions** — the test suite runs on every push and pull request

## Run locally

```bash
git clone <this-repository>
cd kpelle-phrase-collector
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Then open http://127.0.0.1:8000

A demo admin account is seeded for **local runs only** (the login page
shows it in that mode). It is never seeded on a hosted deployment. For
production, set `ADMIN_USERNAME` / `ADMIN_PASSWORD` environment
variables to create your real admin — see [CREDENTIALS.md](CREDENTIALS.md).

Run the tests:

```bash
python -m pytest tests/ -v
```

## Deployment

Production runs on **Render** (app) + **Neon PostgreSQL** (database),
deployed automatically from GitHub: push to `main`, tests run, Render
redeploys. No manual steps after the one-time account connections.

Full click-by-click setup, environment variables, voice-storage options,
backups, and troubleshooting: **[DEPLOYMENT.md](DEPLOYMENT.md)**.
Accounts and secrets: **[CREDENTIALS.md](CREDENTIALS.md)**.

## Contributing

Contributions are welcome — phrases, native-speaker checking, voice
recordings (with consent), and code. Please read
**[CONTRIBUTING.md](CONTRIBUTING.md)** first; the two rules that protect
the project are native-speaker checking and voice consent.

## License

License: to be decided by Samuel Bondo. Until a license is added, please
ask Samuel before reusing this code.
