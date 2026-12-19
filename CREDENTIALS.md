# Credentials & Accounts — Kpelle Phrase Collector

For Samuel Bondo (personal project). Every account and secret in this
project,
where it lives, and how to change it.

> ⚠️ **This repository is public. Never commit real secrets to git** —
> real secrets live only in the Render and Neon dashboards (environment
> variables). This file documents where secrets live and how to set them,
> never any production secret value, and no demo password.

## 1. Demo / testing account (local runs only)

| Field | Value |
|---|---|
| Username | `samuel` |
| Password | shown on the login page in local mode only (not documented here) |
| Role | Admin (can approve pending phrases) |
| When created | Automatically on startup **only for local runs**: users table empty, no `ADMIN_USERNAME`/`ADMIN_PASSWORD` env vars, and no `DATABASE_URL` set (or `ENV=development`) |

The demo account is **never seeded on a hosted deployment**: whenever
`DATABASE_URL` is set (Neon/Render production), no demo account is created.
For production, always set the real admin env vars in section 2 before
sharing the deployed link.

## 2. Real admin account (production) — how to set/change it

Set these two environment variables on Render (service → **Environment** →
**Add Environment Variable**), then redeploy (Render does it automatically
when env vars change):

| Variable | Example value |
|---|---|
| `ADMIN_USERNAME` | `samuel` (or any name you choose) |
| `ADMIN_PASSWORD` | a long password only you know (12+ characters) |

On every startup the app creates that admin if missing, or **updates its
password** if it exists. So to rotate the admin password later: change
`ADMIN_PASSWORD` in Render → save → automatic redeploy → new password works,
old one stops working. No code change, no manual database work.

Once the real admin env vars are set, no demo account is seeded. If a
demo account somehow exists in a production database (for example it was
created locally and the database was copied), either:
- set `ADMIN_USERNAME=samuel` with your own strong `ADMIN_PASSWORD`
  (this overwrites its password — recommended), or
- delete the `samuel` user row in the Neon SQL editor:
  `DELETE FROM users WHERE username = 'samuel';`

## 3. Creating real users

- Anyone can create a normal account at `/register` (username + password,
  minimum 8 characters). Passwords are stored hashed (PBKDF2), never plain.
- Normal users can add phrases (they start as `pending`) and search.
- Only admins see the **Approve** button on pending phrases in the
  dashboard; approving sets the phrase to `checked` with the admin's name.
- To make another user an admin, run in the Neon SQL editor:
  `UPDATE users SET is_admin = 1 WHERE username = '<their-username>';`
- Login protection: 5 failed attempts for a username+IP within 5 minutes
  locks further attempts (HTTP 429) until the window passes.

## 4. Webhook secret

| Item | Detail |
|---|---|
| Env var | `WEBHOOK_SECRET` |
| Where | Render generates it automatically (`render.yaml`). View/change: Render → service → **Environment**. |
| Used as | HTTP header `X-Webhook-Secret: <value>` on `POST /webhooks/phrase-submission` |
| If leaked | Change the value in Render → automatic redeploy → update the sender (WhatsApp bot/form) with the new value. |
| Local testing | Set `WEBHOOK_SECRET` in your shell/`.env`. |

## 5. Session secret

| Item | Detail |
|---|---|
| Env var | `SESSION_SECRET` |
| Where | Render generates it automatically. View/change: Render → **Environment**. |
| Purpose | Signs login session cookies (HttpOnly, SameSite=Lax, Secure on Render via `COOKIE_SECURE=1`). |
| If changed | All users are logged out and must log in again. Safe to rotate anytime. |

## 6. Database connection (Neon)

| Item | Detail |
|---|---|
| Env var | `DATABASE_URL` (pasted into Render by Samuel; `sync: false` in `render.yaml`, never in git) |
| Where the value comes from | Neon dashboard → project → **Connect** → connection string |
| Contains | Database username + password — treat as a password |
| If leaked | Neon dashboard → project → **Roles** → reset the role password, then paste the new connection string into Render `DATABASE_URL`. |

## 7. Accounts Samuel owns (one-time signups)

| Account | Used for | Sign up at |
|---|---|---|
| GitHub | Code repository + automatic tests | https://github.com |
| Neon | PostgreSQL database | https://neon.tech (Continue with GitHub) |
| Render | App hosting + auto-deploy | https://render.com (log in with GitHub) |

Use a strong unique password + two-factor authentication on all three.
These accounts, the repo, the database, and the domain stay under Samuel /
Samuel's control — nothing is hosted inside Muse.

## 8. Voice storage credentials (optional, admin-controlled)

Default voice storage is the Neon database — no extra credentials. If the
admin switches storage at `/admin/settings` to Cloudinary or S3-compatible
storage (Cloudflare R2 / AWS S3 / Supabase Storage), set these in
Render → **Environment** (never in git; the settings page shows only
whether each provider is configured, never the values):

| Provider | Env vars |
|---|---|
| Cloudinary | `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET` (Cloudinary dashboard) |
| S3 / R2 | `S3_ENDPOINT`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, optional `S3_REGION`, `S3_PUBLIC_BASE_URL` (Cloudflare R2 → Manage API tokens) |

If leaked: rotate the API secret/token in Cloudinary/Cloudflare, paste the
new value into Render, redeploy happens automatically. See DEPLOYMENT.md
"Voice storage options" for the recommendation (database now, R2 at scale).

## 9. Security summary (built in, tested)

- Passwords: PBKDF2-HMAC-SHA256, 200,000 iterations, per-user salt.
- Minimum password length 8 on registration.
- Login rate limiting per username+IP (5 fails / 5 min → 429).
- Session cookie: HMAC-signed, HttpOnly, SameSite=Lax, Secure in production.
- Security headers: `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`.
- Webhook requires `X-Webhook-Secret` when `WEBHOOK_SECRET` is set (401 otherwise).
- All secrets from environment variables only; none in code or git.
