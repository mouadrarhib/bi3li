# Bi3Li

Bi3Li starts as a feature-based modular monolith. `backend/app` is a single
FastAPI application; `frontend/src` is a React application with feature modules
and shared app wiring. Unused modules are placeholders.

## Run Bi3Li locally

Requires Python 3.12+, Node.js 20.19+ (20.x) or 22.12+ with npm, and a local
PostgreSQL server. Start each terminal in the project root.

### 1. Install dependencies

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
cd ../frontend
npm ci
```

From the project root, create the local environment file if it does not exist
and open it in an editor:

```bash
test -f backend/.env || (umask 077; cp backend/.env.example backend/.env)
"${EDITOR:-vi}" backend/.env
```

Keep `BI3LI_DB_HOST=localhost`, `BI3LI_DB_PORT=5432`, `BI3LI_DB_NAME=bi3li_db`,
and `BI3LI_DB_USER=postgres` for this setup. Replace the `BI3LI_DB_PASSWORD`
placeholder with your local PostgreSQL password in the editor. `backend/.env`
is Git-ignored.

### 2. Start PostgreSQL and create the database

On Fedora, if you do not already have an initialized PostgreSQL server:

```bash
sudo dnf install postgresql-server postgresql
sudo postgresql-setup --initdb
```

For a new Fedora cluster, edit `/var/lib/pgsql/data/pg_hba.conf` with
`sudoedit /var/lib/pgsql/data/pg_hba.conf`. Set the authentication method
on the `host` entries for `127.0.0.1/32` and `::1/128` to `scram-sha-256`.
Leave the local Unix socket `peer` entry in place. Start the service and set
the local PostgreSQL administrator's password to match `backend/.env` if you
are using that role. `\password` prompts interactively.

```bash
sudo systemctl start postgresql
sudo -u postgres psql -c '\password postgres'
```

If PostgreSQL and credentials are already configured, only the start command
is needed. If you are using the verified user-owned instance instead of the
Fedora service, start it with:

```bash
pg="${XDG_DATA_HOME:-$HOME/.local/share}/bi3li/postgresql"
"$pg/usr/bin/pg_ctl" -D "$pg/data" -l "$pg/server.log" \
  -o "-h localhost -p 5432 -k $pg" -w start
```

Use one PostgreSQL instance at a time. Then, from the project root:

```bash
cd backend
source .venv/bin/activate
python -m app.db.create_database
```

The command creates `bi3li_db` only if it is missing. The configured role must
have permission to create databases. To create it manually instead, run from
the same `backend/` terminal and enter the password when prompted:

```bash
psql -h localhost -p 5432 -W \
  -U "$(python -c 'from app.core.config import DatabaseSettings; print(DatabaseSettings().user)')" \
  -d postgres -c 'CREATE DATABASE bi3li_db;'
```

### 3. Apply migrations and create the first admin

From the same `backend/` terminal, apply the migrations and check
that the database schema matches the models:

```bash
alembic upgrade head
alembic current
alembic check
```

Create your first administrator interactively:

```bash
python -m app.cli create-admin
```

Enter the full name, email, and a password of 15–128 characters, then confirm
the password. Password prompts do not echo. Email addresses are normalized
and must be unique. Only an Argon2id hash is stored.

For future schema changes, generate and review the revision before applying it:

```bash
alembic revision --autogenerate -m "describe schema change"
alembic upgrade head
```

To preview the users migration rollback without executing it, run
`alembic downgrade 414c6600b44b:base --sql`. Running `alembic downgrade -1`
with the users migration as the current revision drops the `users` table, so
only run it if you intend to remove its data.

### 4. Start the backend and frontend

Backend terminal (the same `backend/` terminal):

```bash
python -m uvicorn app.main:app --reload --no-proxy-headers --host 127.0.0.1 --port 8002
```

In a second terminal, from the project root:

```bash
cd frontend
npm run dev
```

Open [http://localhost:5173](http://localhost:5173). Vite forwards same-origin
`/api` requests to FastAPI on port `8002`. The frontend restores an existing
session with `/api/v1/auth/me`, then opens the protected dashboard or sign-in.

### Frontend authentication

Run PostgreSQL, FastAPI, and Vite as described above, apply the latest migration,
configure the Fernet key, and create a local account before starting.
Use [http://localhost:5173/auth/login](http://localhost:5173/auth/login), or
keep using `127.0.0.1` consistently if you prefer that address. The browser sends
cookies and its `Origin` automatically. If HTTPS is not available and your local
browser rejects Secure cookies, set `BI3LI_AUTH_COOKIE_SECURE=false` in
`backend/.env` with `BI3LI_AUTH_ENVIRONMENT=development` and restart FastAPI.
Production still requires Secure cookies and an explicitly trusted HTTPS origin.

The browser manages authentication cookies. The frontend holds one-time recovery
codes in memory only until you leave the flow or reload, and it does not store
passwords, session tokens, or MFA codes. Save recovery codes privately if you
download or copy them.

#### Manual testing checklist

1. Open `/dashboard` while signed out. Check the sign-in redirect, invalid
   credentials feedback, and that submitting twice does not create duplicate requests.
2. Sign in to a new account, scan the QR code in an authenticator app, verify
   a six-digit code, and copy or download the six recovery codes. Select
   **Done** to open the dashboard, then reload to confirm session restoration.
3. Verify MFA with **Remember this browser** enabled. Sign out normally and
   sign in again to confirm MFA is skipped. Use **Forget this browser on sign
   out** to confirm the next login asks for MFA again.
4. From a fresh MFA session, regenerate recovery codes and revoke trusted
   browsers. From a trusted-browser session, check that both actions explain
   why recent MFA is required.
5. In an untrusted browser, choose **Use a recovery code**, enter the password,
   and redeem a saved code. Verify that the dashboard is unavailable until
   you enroll the replacement authenticator. Confirm the old code and previous
   sessions no longer work.
6. Check the mobile flow at 360, 390, and 430 px, and the tablet/desktop
   layouts at 768 and 1440 px. Try an expired challenge and a revoked or
   expired session; the next server check should send you back to sign-in.

The API cannot restore the current MFA step after a reload or provide a
standalone MFA step-up. Restart sign-in if you reload mid-challenge. If an
action needs recent MFA, sign out and forget this browser first, or use a
private window. Session expiry is detected on server checks; the frontend
does not poll `/me`, because that would keep idle sessions alive.

From `frontend/`, run:

```bash
npm run lint
npm run typecheck
npm run build
```

### 5. Verify connectivity and run unit tests

```bash
curl -fsS http://127.0.0.1:8002/api/v1/health
curl -fsS http://127.0.0.1:8002/api/v1/health/db
curl -fsS http://localhost:5173/api/v1/health/db
```

All three return `{"status":"ok"}` when the services are up. If PostgreSQL is
unreachable, the database health endpoint returns HTTP `503`, while API
liveness remains available.

Run the backend unit tests from a separate terminal at the project root.
They use mocks and do not require PostgreSQL or network access:

```bash
cd backend
source .venv/bin/activate
python -m pytest
```

For the frontend TypeScript check and production build, run `npm run build`
from `frontend/`.

### 6. Stop the services

Press `Ctrl+C` in the frontend and backend terminals to stop the apps. To
stop PostgreSQL when it is no longer needed:

```bash
sudo systemctl stop postgresql
```

For the user-owned instance, use:

```bash
pg="${XDG_DATA_HOME:-$HOME/.local/share}/bi3li/postgresql"
"$pg/usr/bin/pg_ctl" -D "$pg/data" -w stop
```

## Email/password login

`POST /api/v1/auth/login` accepts a JSON object with `email` and `password`.
The API validates and normalizes the email and verifies the password against
the stored Argon2id hash.

| Status | Result |
| --- | --- |
| `200` | With a valid trusted browser for the same account: `{"status":"authenticated"}` and fresh session and trust cookies. Otherwise: a `login_challenge` cookie and `{"status":"mfa_setup_required"}` if MFA is not enabled, or `{"status":"mfa_required"}` if it is. |
| `401` | `{"detail":"Invalid credentials"}` for an unknown email, wrong password, or inactive account. |
| `422` | `{"detail":"Invalid login request"}` for an invalid request body. |
| `429` | `{"detail":"Too many login attempts"}` with a `Retry-After` header in seconds. |

The challenge cookie is `HttpOnly`, `SameSite=Lax`, and scoped to `/api/v1/auth`.
It expires after five minutes by default; PostgreSQL stores only the token's
hash. The challenge itself never authorizes access.

Optional settings in `backend/.env`:

| Variable | Default | Purpose |
| --- | --- | --- |
| `BI3LI_AUTH_CHALLENGE_TTL_SECONDS` | `300` | Challenge and cookie lifetime. |
| `BI3LI_AUTH_COOKIE_SECURE` | `true` | Require HTTPS for auth cookies. Can be set to `false` only in development. |
| `BI3LI_AUTH_LOGIN_RATE_LIMIT_ATTEMPTS` | `5` | Requests allowed per client IP in one window. |
| `BI3LI_AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS` | `60` | Rate-limit window length. |

Login and recovery have separate per-IP rate-limit buckets in PostgreSQL.
Workers share the buckets, which survive backend restarts until they expire.
Expired entries are pruned in batches as requests are admitted. Apply
`alembic upgrade head` before serving auth traffic. Keep proxy headers disabled
with the local Vite proxy: it can forward incoming headers, and proxied
requests share the loopback bucket. Only trust forwarded addresses from a
proxy that strips client-supplied forwarding headers and sets its own.
Auth endpoints that parse JSON reject request bodies over 16 KiB (`413`).

## Authenticator app enrollment and verification

Create a Fernet key once in `backend/.env` before serving the MFA endpoints.
From `backend/`, with the virtual environment active and `.env` already configured:

```bash
python - <<'PY'
from cryptography.fernet import Fernet
from dotenv import dotenv_values, set_key

name = "BI3LI_AUTH_MFA_ENCRYPTION_KEY"
if not dotenv_values(".env").get(name):
    set_key(".env", name, Fernet.generate_key().decode("ascii"))
PY
alembic upgrade head
alembic current
```

Keep the key private and persistent: replacing it makes existing factors
unreadable. Restart the backend after changing its environment. Missing or
invalid encryption configuration returns `503` from the MFA endpoints.

- **`POST /api/v1/auth/mfa/setup`** — Send the `login_challenge` cookie; no
  request body is needed. Returns `200` and `{"qr_code_base64":"..."}` with
  `Cache-Control: no-store`. Display the decoded PNG and scan it in an
  authenticator app under the issuer **Bi3Li**. The pending QR is reused
  until verification succeeds. An enabled factor returns `409` and no QR.
  Treat the QR as sensitive because it can enroll an authenticator.
- **`POST /api/v1/auth/mfa/verify`** — Send the same cookie and JSON
  `{"code":"<six ASCII digits>"}` as a string to preserve leading zeros.
  Include `"remember_browser": true` to trust this browser after verification.
  Uses the current 30-second TOTP window. On success, returns `200` and
  `{"status":"authenticated"}`, sets the `bi3li_session` cookie, and clears
  the challenge cookie. MFA activation (if pending), challenge consumption,
  and session creation commit together. Initial enrollment and recovery
  re-enrollment also return `recovery_codes` once in this response.

Missing, unknown, expired, or consumed challenges return `401`. Incorrect or
replayed codes return `401` and use one of five attempts. Once all attempts
are used, the challenge returns `429`; log in again for a new challenge.
Verification before setup returns `409`, and malformed input returns `422`.

## Server-side sessions

- **`GET /api/v1/auth/me`** — Send the `bi3li_session` cookie. Returns
  `200` with `id`, `email`, and `full_name`, and records the current activity
  time without extending absolute expiration.
- **`POST /api/v1/auth/logout`** — Send the session cookie and trusted
  `Origin`; no body is needed. Revokes the current session and clears its
  cookie. By default, it preserves browser trust. Send
  `{"forget_browser":true}` and the trust cookie to also revoke trust for
  this browser and clear that cookie. Returns `204` with no content.

Both endpoints return `401` for missing, invalid, revoked, or expired
sessions and for inactive users. PostgreSQL stores only the session token
hash. The cookie is HttpOnly, SameSite=Lax, and scoped to `/`.

All state-changing auth requests must include a trusted `Origin` header.
Missing or untrusted origins return
`403`. Browsers send the header automatically; command-line clients must
set it explicitly, for example `-H 'Origin: http://localhost:5173'`.

Session settings in `backend/.env`:

| Variable | Default | Purpose |
| --- | --- | --- |
| `BI3LI_AUTH_SESSION_IDLE_TIMEOUT_SECONDS` | `1800` | Expire after 30 minutes without authenticated activity. |
| `BI3LI_AUTH_SESSION_ABSOLUTE_TIMEOUT_SECONDS` | `43200` | Expire 12 hours after session creation regardless of activity. |
| `BI3LI_AUTH_RECENT_MFA_SECONDS` | `300` | Maximum MFA age on the current session for revoking all trusted browsers. |
| `BI3LI_AUTH_ENVIRONMENT` | `development` | Set to `production` to enforce Secure cookies even if `BI3LI_AUTH_COOKIE_SECURE` is `false`. |
| `BI3LI_AUTH_CSRF_TRUSTED_ORIGINS` | Localhost and `127.0.0.1` over HTTP on ports `5173` and `8002` in development | JSON list of exact origins. In production, set an explicit list such as `'["https://app.example.com"]'`. |

## Trusted browsers

1. On a new browser, log in and complete MFA. Opt in with `remember_browser`.
2. The API sets a persistent `bi3li_trusted_browser` cookie, scoped to
   `/api/v1/auth`, with HttpOnly, SameSite=Lax, and the environment's Secure
   setting. PostgreSQL stores only the token hash.
3. On subsequent logins, the password and account status are checked first.
   Only a valid, unrevoked token for the same account skips MFA. Successful
   use rotates the token, invalidates the old one, and renews the cookie's
   400-day lifetime. Trust survives logout and browser or server restarts
   while the cookie remains; browsers can shorten its lifetime or remove it.
   Browser trust alone cannot authenticate a request.

**`POST /api/v1/auth/trusted-browsers/revoke-all`** requires the session cookie,
a trusted `Origin`, and MFA within the last five minutes on that session
(configurable). Returns `204`, revokes all browser trust for the account,
and clears the current trust cookie without logging out. Sessions created
through browser trust return `403` for this operation. To obtain a fresh
MFA session in a remembered browser, log out with `forget_browser`, then
log in and complete MFA.

## MFA recovery codes

Save the six single-use codes returned when you first enroll MFA. Codes are
formatted `XXXX-XXXX-XXXX-XXXX`, stored only as hashes, and never returned
again by ordinary MFA verification. Responses containing codes use
`Cache-Control: no-store`.

1. If you lose your authenticator, log in with email and password to obtain
   a `login_challenge`. If browser trust skips MFA, use a private window or
   log out with `forget_browser` first.
2. Send the challenge cookie and `{"code":"<recovery code>"}` to
   **`POST /api/v1/auth/mfa/recover`**. A valid code is consumed immediately.
   The response is `{"status":"mfa_setup_required"}` and replaces the old
   challenge cookie with a restricted one. It does not create a session.
   Invalid or used codes return `401`. Recovery has its own per-IP rate
   limit using the login rate settings, and invalid attempts also count
   toward the challenge’s five-attempt limit. An exhausted limit returns `429`.
3. Use the new challenge cookie at `/api/v1/auth/mfa/setup`, scan the new
   QR code, then submit a code from the new authenticator to
   `/api/v1/auth/mfa/verify`. Only then does the API replace the old
   authenticator, invalidate the remaining recovery codes and other pending
   challenges, revoke existing sessions and browser trust, and return a
   new session and six new recovery codes.

**`POST /api/v1/auth/mfa/recovery-codes/regenerate`** takes no body. It requires
an authenticated session whose MFA verification is recent (five minutes by
default). It invalidates the old set and returns `{"recovery_codes":[...]}`
with six new codes. Regeneration also cancels in-progress recovery challenges
without invalidating ordinary login challenges. A session without recent MFA
receives `403`. Accounts enrolled before recovery codes were added can get
their first set here.

Apply the migration from `backend/` with the virtual environment active:

```bash
alembic upgrade head
alembic current
alembic check
```

Run the mocked auth unit tests from the project root:

```bash
cd backend
source .venv/bin/activate
python -m pytest tests/unit/auth
```
