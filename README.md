# Bi3Li

For owner-only GoWA connection setup, see
[Compte → Connexion WhatsApp](docs/gowa-provider.md#compte--connexion-whatsapp-v104).

Bi3Li starts as a feature-based modular monolith. `backend/app` is a single
FastAPI application; `frontend/src` is a React application with feature modules
and shared app wiring. Unused modules are placeholders.

For the production-shaped Docker stack, local HTTPS staging and the VPS release
procedure, see [Deployment](docs/deployment.md). The Docker defaults bind to
loopback and disable DeepSeek and WhatsApp sending.
For releasing to an existing local Docker pilot, see
[Local release workflow](docs/local-release.md).
For the V1 launch decision, setup controls, and remaining release gates, see
[Milestone 12.8 — V1 release readiness](docs/v1-release-readiness.md).
For a fresh installation of the frozen `v1.0.0` release, use the
[V1 production runbook](docs/v1-production-install.md).
See [Private AI administration](docs/ai-administration.md) for sales account
provisioning, on/off controls, pricing and budget enforcement.
See [Production security and customer data](docs/production-security.md) for
resource limits, quarantine, credential rotation, and operator data procedures.
See [Operational recovery](docs/operational-recovery.md) for encrypted backups,
point-in-time restoration, monitoring, and the `/operations` administration view.
The 25 GiB storage recommendation and 15% free-space warning do not block startup.
At critically low space, new bulk work and automatic attachment downloads pause;
login, the inbox and transcription of already-stored audio stay available.
See [Capacity and transcription verification](docs/capacity-verification.md)
for the isolated benchmark commands and VPS sizing evidence.
See [GoWA standalone evaluation](evaluation/gowa/README.md) for the separate
loopback-only lab, offline findings, and proposed live test.
See [Experimental GoWA provider](docs/gowa-provider.md) for Bi3Li's opt-in
account bindings, readiness check, incident reconciliation, and automatic-sending opt-in.
See [GoWA live Bi3Li staging](evaluation/gowa/staging-evaluation.md) for the
local inbox, manual test procedure, and measured results.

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
session with `/api/v1/auth/me`, then opens Conversations or sign-in. Use
**Account** in the inbox navigation to open the account-security dashboard.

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
   **Done** to open Conversations, then reload to confirm session restoration.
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

## WhatsApp conversation database (Milestone 2.1)

From `backend/` with the virtual environment active, apply revision
`82ad4bced3aa` and check it against the models:

```bash
alembic upgrade head
alembic current --check-heads
alembic check
python -m pytest tests/unit/whatsapp tests/unit/contacts tests/unit/conversations
```

- `app.whatsapp` stores multiple numbers per user. A WhatsApp phone number ID
  identifies a single connected number. There are no credential fields.
- `app.contacts` stores one contact per user and WhatsApp ID. `app.conversations`
  stores one conversation per account and contact. Composite foreign keys enforce
  ownership for accounts, contacts, messages, status events, and attachments.
  Replies must reference a message in the same conversation.
- Messages support text, image, audio, video, document, and template types.
  Supplied WhatsApp message IDs must be unique. Outbound messages can be stored
  before a provider ID is assigned. Store only non-secret data in JSONB provider
  metadata and error details; attachment paths are storage references.
- Timestamps use PostgreSQL `TIMESTAMP WITH TIME ZONE`; the app's database
  connections use UTC. Conversation lists are newest-first with empty threads
  last. For the next message page, pass the last row's `(message_timestamp, id)`
  to `list_messages` as `before`. Both sorts have matching indexes.

The migration only adds tables and indexes. Downgrading this revision deletes
the six new tables and their data.

## WhatsApp Cloud API connection (Milestone 2.2)

Set these values in your existing `backend/.env`:

| Variable | Value |
| --- | --- |
| `META_ACCESS_TOKEN` | Meta access token with `whatsapp_business_management` and access to the configured WhatsApp Business Account. |
| `META_APP_SECRET` | App secret from the Meta app dashboard. |
| `META_VERIFY_TOKEN` | Private verification token you choose. |
| `META_WABA_ID` | WhatsApp Business Account ID (digits). |
| `META_PHONE_NUMBER_ID` | Meta's phone number ID (digits). |
| `META_DISPLAY_NUMBER` | The account's display phone number with country code. |
| `META_AUTHORIZED_RECIPIENT` | Authorized recipient's phone number with country code. |
| `META_API_VERSION` | Supported Graph API version in `vNN.N` format. |

Keep the access token, app secret, and verification token private. Phone numbers
can include a leading `+` and formatting spaces, hyphens, periods, or parentheses.
The connection check validates all eight settings locally. Only the access token
is sent as a credential; the app secret, verification token, and authorized
recipient are not verified by Meta in this milestone.

Run the mocked unit tests from `backend/` with the virtual environment active:

```bash
python -m pytest
```

Run the live check separately from the same directory. It doesn't require
PostgreSQL:

```bash
python -m app.cli check-whatsapp
```

The command uses read-only Graph API requests to verify the WABA ID, find the
phone number ID within that account, and compare the normalized display number.
It exits `0` when all three match or `1` for invalid configuration, a mismatch,
or a connection failure. It never prints credentials or changes the Meta account.

## WhatsApp webhook (Milestone 2.3)

Configure the Meta settings in `backend/.env` as above. The webhook uses
`META_VERIFY_TOKEN` for the GET challenge and `META_APP_SECRET` to authenticate
POST bodies. Meta and Bi3Li must use the same verification token; keep both
values private.

From `backend/`, with the virtual environment active, apply migrations and
associate the Meta test number with an existing active Bi3Li user:

```bash
alembic upgrade head
python -m app.cli associate-whatsapp --email user@example.com
```

The command checks the configured identity against Meta with read-only requests
and requires you to type `yes` before it writes the association. Running it
again for the same active association is safe. It cannot transfer a number to
another user.

### Cloudflare Tunnel

Start the backend from `backend/` on the same machine as `cloudflared`:

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8002 --no-proxy-headers --no-access-log
```

In the Cloudflare dashboard, open **Networking → Tunnels**, select the existing
tunnel, and add or edit a **Published application** on its **Routes** tab:

| Setting | Value |
| --- | --- |
| Public hostname | `webhook.mouadrarhib.com` |
| Path (regular expression) | `^/api/v1/whatsapp/webhook$` |
| Service URL | `http://localhost:8002` |

If the form has separate **Type** and **URL** fields, select **HTTP** and
enter `localhost:8002` in the URL field. If it has a single **Service URL**
field, enter `http://localhost:8002`. Keep the webhook path in the **Path**
field. The public callback uses HTTPS; the local backend uses HTTP.

Keep the existing connector running. The route forwards the full path to
FastAPI. Remove any broader route for this hostname that points to Bi3Li.
If the tunnel is locally managed, use the same `hostname`, `path`, and
`service` in its existing `ingress` rules, before the catch-all rule.

To restrict this hostname at the edge as well, open **Security rules** for
`mouadrarhib.com` and create a WAF custom rule with action **Block** using
this expression:

```text
(http.host eq "webhook.mouadrarhib.com" and
 (http.request.uri.path ne "/api/v1/whatsapp/webhook" or
  not (http.request.method in {"GET" "POST"})))
```

Only GET and POST to the webhook should reach Bi3Li through this hostname.
Do not require a Cloudflare Access login or browser challenge for the callback:
Meta authenticates with the configured verify token and POST signature. Keep
request inspection and logs that capture query strings or bodies disabled;
Meta sends the verify token in the GET query string.

### Meta verification and manual testing

1. Confirm the path restriction without sending any credentials:
   `curl -i https://webhook.mouadrarhib.com/api/v1/health` should be blocked
   (`403` with the WAF rule), never returning Bi3Li's health response.
2. In the Meta app dashboard under **WhatsApp → Configuration**, set the
   callback URL to `https://webhook.mouadrarhib.com/api/v1/whatsapp/webhook`
   and enter the value of `META_VERIFY_TOKEN` from `backend/.env`. Click
   **Verify and save**. Bi3Li returns Meta's challenge as plain text when
   the mode and token match. Then subscribe to the **messages** webhook field
   for the test WhatsApp Business Account.
3. From your Meta-authorized test recipient's WhatsApp app, manually send a
   text to the test display number, then send a reply or an image. Check in
   PostgreSQL that the contact and conversation belong to the associated user,
   the inbound messages exist, and each message increased `unread_count` once.
   Check `messages.reply_to_id` for a reply to a stored message in that
   conversation, and `message_attachments` for media metadata. No media is
   downloaded.
4. If a delivery is retried, verify that the same WhatsApp message ID still
   appears once and did not increment unread again. Unsupported message types
   and events for unassociated numbers are acknowledged without writing inbound
   messages.

Run the mocked backend unit tests with `python -m pytest` from `backend/`.

## Outgoing WhatsApp text (Milestone 2.4)

From `backend/`, apply the migration with `alembic upgrade head` before
starting the backend with this milestone. The configured Meta test number
must be associated with your Bi3Li user, the access token must have
`whatsapp_business_messaging`, and the Meta **messages** webhook subscription
must remain active for delivery and read updates.

`POST /api/v1/conversations/{conversation_id}/messages` accepts a JSON
`content` string (1–4,096 characters, nonblank) and requires a UUID
`Idempotency-Key` header, a signed-in Bi3Li session cookie, and a trusted
`Origin`. Sending is restricted to the configured WhatsApp account and
`META_AUTHORIZED_RECIPIENT`. The conversation must belong to the signed-in
user and have received an inbound message less than 24 hours ago. Sending
does not extend that window or increment unread counts.

### Manual send and delivery check

1. From the configured authorized recipient's WhatsApp app, send a text to
   the Meta test number. Find the new or updated conversation ID in PostgreSQL
   for the associated Bi3Li user. Use a valid `bi3li_session` cookie for that
   user in your API client.
2. Send one request to the **local** backend. This example assumes a private
   curl cookie jar containing the local session and the default trusted
   development origin. Save the key to retry this same request.

   ```bash
   export CONVERSATION_ID='<conversation UUID>'
   export COOKIE_JAR='<private path to your curl cookie jar>'
   KEY=$(uuidgen)
   curl -i --cookie "$COOKIE_JAR" \
     -H 'Origin: http://localhost:5173' \
     -H "Idempotency-Key: $KEY" \
     -H 'Content-Type: application/json' \
     --data '{"content":"Bi3Li manual test"}' \
     "http://localhost:8002/api/v1/conversations/$CONVERSATION_ID/messages"
   ```

3. Expect `201` with `status: sent` when Meta accepts the message. Repeat
   exactly the same request with the same key: `200` returns the existing
   message ID and current status without sending again. The same key with
   different text returns `409`; use a fresh key for each intentional new
   message.
4. Check that the text arrives and open it on the recipient's phone. Inspect
   `messages.status` and `message_statuses` for the returned Bi3Li message ID.
   Meta's signed webhooks update delivery status to `delivered` or `read`
   when reported, or record `failed`. Duplicate callbacks do not add another
   history entry, and late callbacks do not downgrade `read` or `delivered`.

A definite Meta rejection returns `502` with a persisted `failed` message. A
timeout or other uncertain outcome returns `202` with `pending`. Reuse the
same key to inspect the saved result; do not use a new key to retry an
uncertain delivery, since Meta may already have accepted it. Bi3Li does not
automatically resend pending messages.

## Conversation history (Milestone 2.5)

From `backend/`, run `alembic upgrade head` before starting the backend. The
migration adds a version for safe unread updates and an index for
account-filtered conversation lists.

All endpoints below require a valid `bi3li_session` cookie. Conversation
details, history, and mark-as-read return `404` for missing conversations
and for conversations owned by another user.

| Endpoint | Behavior |
| --- | --- |
| `GET /api/v1/conversations` | Lists the user's conversations by latest activity, with empty conversations last. Includes contact and WhatsApp account details, the latest stored message preview, `unread_count`, and `read_version`. |
| `GET /api/v1/conversations/{conversation_id}` | Returns the same details for one conversation. |
| `GET /api/v1/conversations/{conversation_id}/messages` | Returns newest messages first, including direction, content, current status, reply previews, and attachment metadata. The message ID breaks timestamp ties. |
| `POST /api/v1/conversations/{conversation_id}/read` | Clears the local unread count using the `read_version` the client saw. Returns `204`, or `409` if a newer inbound message arrived. Requires a trusted `Origin`. |

The conversation list accepts `account_id` (Bi3Li's WhatsApp account UUID),
`unread=true` or `unread=false`, and `search` (case-insensitive substring
of the contact's name or phone number). Combine filters as needed.

Both lists accept `limit` (default `30`, maximum `100`) and return
`{"items": [...], "next_cursor": "...", "has_more": true}`. Use `next_cursor`
as the `cursor` parameter on the same list with the same filters. A
`null` cursor and `has_more: false` mean there are no older results. Invalid
or mismatched cursors return `422`.

Examples using a private curl cookie jar with a local session:

```bash
BASE=http://localhost:8002/api/v1/conversations
curl --cookie "$COOKIE_JAR" --get "$BASE" \
  --data-urlencode "account_id=$ACCOUNT_ID" \
  --data-urlencode 'unread=true' \
  --data-urlencode 'search=Example'

curl --cookie "$COOKIE_JAR" "$BASE/$CONVERSATION_ID"
curl --cookie "$COOKIE_JAR" "$BASE/$CONVERSATION_ID/messages?limit=30"

# Set NEXT_CURSOR to the value returned by the previous messages page.
curl --cookie "$COOKIE_JAR" --get "$BASE/$CONVERSATION_ID/messages" \
  --data-urlencode "cursor=$NEXT_CURSOR"

# Example: the conversation details returned read_version 7.
curl -i --cookie "$COOKIE_JAR" "$BASE/$CONVERSATION_ID/read" \
  -H 'Origin: http://localhost:5173' \
  -H 'Content-Type: application/json' \
  --data '{"read_version":7}'
```

Opening a conversation or fetching messages does not clear unread counts.
After a `409`, refresh the details and newest messages before marking the
updated conversation as read.

## Real-time updates (Milestone 2.6)

From `backend/` with the virtual environment active, install the WebSocket
transport dependency and run one backend worker:

```bash
python -m pip install -e '.[test]'
python -m uvicorn app.main:app --host 127.0.0.1 --port 8002 --workers 1 \
  --no-proxy-headers --no-access-log --ws auto --ws-max-size 1024 \
  --ws-ping-interval 20 --ws-ping-timeout 20
```

Connect to `ws://localhost:8002/api/v1/ws` locally. The handshake requires the
existing `bi3li_session` cookie and exactly one trusted `Origin` from
`BI3LI_AUTH_CSRF_TRUSTED_ORIGINS` (including the existing development defaults).
Do not put session credentials in the URL. The socket is receive-only;
browsers answer the native WebSocket heartbeat automatically.

Each authenticated connection receives updates only for its user, including
when several tabs or devices are connected. Session checks run before sending
an event and at least every 15 seconds while idle, without extending the
session lifetime. Invalid, expired, or revoked sessions are rejected or closed
with policy code `1008`. A slow connection whose queue fills is closed with
`1013`; reconnect and refresh through REST.

Events are sent only after the database transaction commits. Every event has
an `event_id` (UUID), `type`, UTC `timestamp`, and `data`. For example:

```json
{
  "event_id": "692257ab-04fa-4edf-9583-b85b316a8bcb",
  "type": "message.status_updated",
  "timestamp": "2026-12-28T12:00:00Z",
  "data": {
    "conversation_id": "2b8aaf00-68d3-477a-a3d6-cf35062b5bd1",
    "message_id": "161ea4fe-e60b-447e-8ef2-344fc3935db7",
    "status": "delivered"
  }
}
```

| Type | When it's sent |
| --- | --- |
| `message.received` | A new inbound message was saved. |
| `message.sent` | Meta first confirmed an outgoing send. |
| `message.status_updated` | An outgoing message was saved as `pending` or advanced to `delivered`, `read`, or `failed`. |
| `conversation.created` | An inbound message created a conversation. |
| `conversation.updated` | Inbound or outgoing activity changed an existing conversation. |
| `conversation.read` | An explicit mark-as-read request succeeded. |
| `label.created`, `label.updated`, `label.deleted` | A custom label definition changed. |
| `contact.labels_updated` | A custom label was assigned to or removed from a contact. |
| `assistance.updated` | A conversation's human-assistance request opened, changed, or was resolved. |

Message events carry `conversation_id`, `message_id`, `status`, and
`idempotency_key` (null for inbound and older messages without a key).
Conversation events carry `conversation_id`. Fetch details and message text
through the existing authenticated REST endpoints.

Label events carry `label_id`; assignment events also carry `contact_id`.
Refetch the label catalog and, for definition edits, deletions, and assignment
changes, the conversation summaries. These events do not invalidate the
message history or Client Fiche. Refetch current label data on reconnect;
missed events are not replayed.

Assistance events carry `conversation_id` and `revision`. Refetch the conversation
summary, filtered list and label counts, without reloading its message history.

### Manual WebSocket test

1. Sign in locally. In the browser console of a tab on a trusted origin
   (for example `http://localhost:5173`), open the socket:

   ```js
   const updates = new WebSocket("ws://localhost:8002/api/v1/ws");
   updates.onmessage = ({ data }) => console.log(JSON.parse(data));
   updates.onclose = ({ code }) => console.log("WebSocket closed:", code);
   ```

2. Open a second signed-in tab and repeat. Manually send an inbound WhatsApp
   test message, use the Milestone 2.4 REST send example for a reply, or mark
   the conversation as read. Both tabs for that user should receive the
   corresponding notifications. A separate session for a different user
   should receive none of them.
3. Close one tab and confirm the other still receives events. Log out using
   the session that owns the remaining socket and confirm it closes by the
   next session check.
4. Reconnect after signing back in and refresh `GET /api/v1/conversations`
   and `GET /api/v1/conversations/{conversation_id}/messages`. If you loaded
   older pages before disconnecting, refresh the newest page first. PostgreSQL
   is the source of truth: the in-memory stream does not replay events missed
   during a disconnect or restart, and events from concurrent requests may
   arrive out of order.

The public WhatsApp callback can remain restricted to the webhook path;
connect to the WebSocket on the local backend for this milestone.

## Conversations UI (Milestones 2.7 and 2.8)

Apply the backend migrations and start the single-worker backend with WebSockets
enabled as described above. Start Vite, sign in, and open `/conversations`.
Desktop shows the workspace navigation, conversation list, and chat together.
On mobile, selecting a conversation opens a full-screen chat with a back button.

Vite forwards `/api/v1/ws` to the local backend while preserving the browser's
origin and existing session cookie. Updates are notifications: the UI refreshes
the affected data over REST and refreshes again after reconnecting. The inbox
uses real conversation and message data throughout.

- The account filter loads every account you own, including accounts that have
  no conversations.
- If a send is unconfirmed, use **Check send** in the same inbox session.
  It reuses the original idempotency key. The inbox reconciles the pending
  message with the canonical ID from REST history, the send response, or a
  WebSocket update. The backend's test-recipient and 24-hour rules apply.
- The UI displays attachment metadata only. It does not download attachments.

### Manual checklist

1. Sign in and open Conversations at widths of 360, 390, 430, 768, and 1440 px.
   Check loading, empty, error, and expired-session states.
2. Search by contact name or number, switch unread and account filters, and
   scroll through multiple list pages. Open a conversation and load older
   messages without losing your scroll position.
3. Send a test text manually and check pending, sent, delivered, read, and
   failed states as applicable. Confirm a retried request produces one message.
4. Receive a message while at the bottom and again while reading older
   messages. Confirm only the first case scrolls to the newest message. Open
   and mark a conversation read, and check that newer unread messages are
   preserved if they arrive during the read update.
5. With two signed-in tabs or devices, check that new messages, status changes,
   and unread counts agree. Disconnect one client, make another change, then
    reconnect and confirm the missed update is restored from REST.

## WhatsApp accounts and message synchronization (Milestone 2.9)

With a signed-in session, `GET /api/v1/whatsapp/accounts` returns an array
containing `id`, `phone_number`, `display_name`, and `is_active` for each
WhatsApp account you own. `is_active` is the stored connection state in
Bi3Li; this endpoint does not check Meta live. Accounts are returned even
if they have no conversations. An account with no conversations can be
selected in the inbox and shows an empty result.

Send responses, conversation message history, and outgoing WebSocket events
include `idempotency_key`. The key is null for inbound messages and older
outgoing messages that were stored without one. A repeated send with the same
key and content returns the saved message without sending again. Reusing the
key with different content returns `409`.

To check synchronization manually, open the same conversation in two tabs.
Send a text in one tab and check that the pending bubble becomes the saved
message rather than appearing twice. Confirm delivery updates don't revert
to earlier statuses. If a send is unconfirmed, use **Check send** to retry
with the original key.

## WhatsApp media (Milestone 2.10)

Install the updated backend dependencies (`python -m pip install -e '.[test]'`)
and install FFmpeg so `ffprobe` is on `PATH`. On Fedora, `ffmpeg-free` provides
it. Apply `alembic upgrade head` and restart the single-worker backend.
The API also runs the inbound download worker; no separate service is needed.

Set `BI3LI_MEDIA_ROOT` in `backend/.env` to a private storage directory. It
defaults to `backend/.media`; relative paths are resolved from `backend/`.
The API creates the directory if needed and requires owner-only permissions
(use `chmod 700` on an existing directory). Never serve it as a static
directory or route it through the public webhook tunnel.

| Type | Accepted formats | Max size |
| --- | --- | --- |
| Images | JPEG, PNG | 5 MB |
| Documents | Unencrypted PDF | 100 MB |
| Audio | MP3 and OGG/Opus; for `voice=true`, see the browser recording formats below | 16 MB |
| Video | MP4 with H.264 and optional AAC | 16 MB |

Send one file using `POST /api/v1/conversations/{conversation_id}/messages/media`
with multipart fields
`file`, optional `caption` (up to 1,024 characters for images, PDFs, and
videos), and optional `voice` (`false` by default). The request requires a
trusted `Origin`, the session cookie, and a UUID `Idempotency-Key`. Only the
configured test recipient may receive media, within the same 24-hour window
as text. Status updates use the existing message history and WebSocket events.

Example for a manually authorized send from the local backend:

```bash
KEY=$(uuidgen)
curl -i --cookie "$COOKIE_JAR" \
  -H 'Origin: http://localhost:5173' \
  -H "Idempotency-Key: $KEY" \
  -F 'file=@photo.jpg;type=image/jpeg' \
  -F 'caption=Example caption' \
  "http://localhost:8002/api/v1/conversations/$CONVERSATION_ID/messages/media"
```

Reuse the same key and file for a retry; Bi3Li returns the saved message and
does not upload or send again. A failed upload records `failed`. If Meta's
send result is uncertain, the message stays `pending` until a signed status
event resolves it. Do not retry an uncertain send with a new key.

Inbound media metadata is saved before the webhook returns. Downloads use the
configured WhatsApp account, verify the expected size and checksum, and retry
transient errors up to five attempts with increasing delays. Each attempt
requests a fresh Meta media URL. History exposes attachment `availability`
as `pending`, `available`, or `unavailable`; the worker emits
`conversation.updated` when it finishes.

Use the attachment ID from message history to stream a supported file:

```bash
curl --cookie "$COOKIE_JAR" -H 'Range: bytes=0-1023' \
  "http://localhost:8002/api/v1/conversations/attachments/$ATTACHMENT_ID/content" \
  --output sample.part
```

Add `?download=true` to request an attachment download. PDFs always download.
Pending content returns `409`; unavailable or unowned content returns `404`.
Meta credentials, temporary URLs, and local storage paths are never returned.

For a manual check, send media from the authorized WhatsApp account to the
test number and confirm the attachment becomes available in history. Download
it with the owning session and confirm a different session cannot retrieve it.
For outgoing media, check that repeating the same multipart request with the
same key creates only one WhatsApp message.

## Media in Conversations (Milestone 2.11)

The Conversations UI requires the Milestone 2.10 backend migration and a
restarted backend with its media worker and private storage available. The
UI uses the authenticated API for every upload, playback, preview of a saved
file, and download.

- Use the paperclip to select a JPEG, PNG, PDF, MP3, OGG/Opus, or H.264 MP4.
  Review it before sending and optionally add a caption to an image, PDF,
  or video. Audio does not support captions.
- Use the microphone to record, stop, and review a voice note before sending.
  Recording requires microphone permission and `localhost` or HTTPS.
- Open images full screen, download PDFs from their file cards, and play
  videos inline. Audio shows a seek control, elapsed time, duration, and
  playback speed. After playback starts, a waveform appears when the browser
  can decode the audio through Web Audio.
- If an upload fails definitively, retry from the preview. For an uncertain
  send, use **Check send**; it reuses the original idempotency key. Incoming
  media may show **Preparing attachment** until the download worker finishes.

### Manual media checklist

1. At 360, 390, 430, 768, and 1440 px, check the composer, preview, caption
   field with the mobile keyboard open, and full-screen image close control.
2. Send each supported file type to the authorized recipient. Check progress,
   captions where supported, and the delivery status in a second inbox tab.
3. Receive an image, PDF, audio file, and video. Verify they become available,
   the PDF downloads, video plays inline, and audio can seek and change speed.
4. Deny microphone permission, retry with permission, cancel a recording,
   and then record and preview one before sending. Try a browser without
   microphone recording support to verify the fallback message.
5. Interrupt a send and use **Check send**. Check that the same message
   appears once, then reconnect a tab and verify the attachment is still available.

## Cross-browser voice notes (Milestone 2.12)

Install FFmpeg and FFprobe on the backend machine. FFmpeg must include the
`libopus` encoder. On Fedora, install `ffmpeg-free`; on Ubuntu, install
`ffmpeg`. Verify the binaries and encoder:

```bash
ffmpeg -version
ffprobe -version
ffmpeg -hide_banner -encoders | grep libopus
```

The backend looks for `ffmpeg` and `ffprobe` on `PATH`. If needed, set
`BI3LI_MEDIA_FFMPEG` and `BI3LI_MEDIA_FFPROBE` in `backend/.env` to their
executable paths. The FFprobe setting also applies to regular audio and video
attachments, including incoming media. Restart the backend after changing
these settings.

The browser selects a supported recording format with `MediaRecorder`.
The existing media endpoint accepts WebM, MP4/M4A, and OGG audio when
`voice=true`. The backend validates the actual audio and converts it to mono
OGG/Opus for WhatsApp. Compatible mono OGG/Opus is kept without re-encoding.
Recordings are limited to 16 MB and five minutes, with a one-second allowance
for the last browser audio chunk. Uploaded audio files without `voice=true`
still use the regular attachment format rules.

For a manual check, record, preview, and send a short note in a WebM-capable
browser, an MP4-capable Safari browser, and a browser that records OGG/Opus.
Check that each arrives as a WhatsApp voice note. On mobile, use a secure HTTPS
origin and grant microphone permission. Cancel a recording to verify the
microphone is released, and reuse **Check send** after an interrupted request.

## Local fihrIA-ASR (Milestone 3.1)

[fihrIA-ASR 0.6B GGUF](https://huggingface.co/fihriaLab/fihrIA-ASR-0.6B-GGUF)
runs on CPU at `http://127.0.0.1:8090` using llama.cpp build **9199 or newer**.
Run these commands from the Bi3Li root.

### Install or reuse local files

Check `command -v llama-server` and `llama-server --version` if it is on `PATH`.
Reuse a compatible installation and existing weights. The startup script
accepts `LLAMA_SERVER` and `FIHRIA_MODEL_DIR` overrides. It otherwise looks in
`.local/fihria-asr/server/`, then on `PATH` for the executable, and in
`.local/fihria-asr/model/` for the weights. Keep the server's shared libraries
beside the binary if using a release archive.

On this machine, the existing `automotive-crm` assets can be linked once:

```bash
speech="$(realpath ../automotive-crm/.local/speech/fihria)"
mkdir -p .local/fihria-asr
ln -sT "$speech/llama-b13171" .local/fihria-asr/server
ln -sT "$speech/9214202587e3" .local/fihria-asr/model
```

If no compatible server is installed, this is the verified upstream
Linux x86-64 CPU release. Skip this step when reusing a server:

```bash
mkdir -p .local/fihria-asr
(
    set -e
    cd .local/fihria-asr
    curl -fLO https://github.com/ggml-org/llama.cpp/releases/download/b13171/llama-b13171-bin-ubuntu-x64.tar.gz
    tar -xzf llama-b13171-bin-ubuntu-x64.tar.gz
    ln -sT llama-b13171 server
    ./server/llama-server --version
)
```

If you are missing any model files, use `curl` to fetch only those files
from the official repository:

```bash
(
    set -e
    model_dir="${FIHRIA_MODEL_DIR:-.local/fihria-asr/model}"
    mkdir -p "$model_dir"
    base=https://huggingface.co/fihriaLab/fihrIA-ASR-0.6B-GGUF/resolve/9214202587e33a5d26772567df96ab529b5e5343
    for name in fihria-asr-0.6b-Q4_K_M.gguf mmproj-fihria-asr-0.6b-BF16.gguf sample.wav; do
        if [ ! -s "$model_dir/$name" ]; then
            curl -fL "$base/$name" -o "$model_dir/$name.part"
            mv "$model_dir/$name.part" "$model_dir/$name"
        fi
    done
)
```

The `.local/fihria-asr/` directory is Git-ignored.

### Start, verify, and stop

Start the server in the foreground:

```bash
./scripts/start-fihria-asr.sh
```

The script enables the Jinja chat template and uses the publisher's
8192-token context, f16 KV cache, batch size 2048, and microbatch size 512.
One server slot gives the local transcription the full context. The process
listens only on loopback with the web UI and slot monitoring disabled.

In a second terminal, check health and transcribe the official 3.11-second
sample (`curl`, `base64`, and `jq` required):

```bash
curl -fsS http://127.0.0.1:8090/health
(
    set -o pipefail
    sample="${FIHRIA_MODEL_DIR:-.local/fihria-asr/model}/sample.wav"
    base64 -w0 "$sample" |
        jq -Rs '{messages: [{"role":"system","content":""},
            {"role":"user","content":[{"type":"input_audio",
            "input_audio":{"data":.,"format":"wav"}}]}],
            temperature: 0, max_tokens: 512}' |
        curl -fsS --max-time 120 -H 'Content-Type: application/json' --data-binary @- \
            -w '%{stderr}Request time: %{time_total}s\n' \
            http://127.0.0.1:8090/v1/chat/completions |
        jq -er '.choices[0].message.content | strings | select(length > 0)'
)
```

Health should return `{"status":"ok"}`. After the `language Darija` prefix
and optional `<asr_text>` marker, expect `التلفون ديالي طاح وتهرس ليه l'écran`.
For Linux memory usage, replace `12345` with the PID printed at startup:

```bash
grep -E '^Vm(RSS|HWM):' /proc/12345/status
```

`VmRSS` is current resident memory; `VmHWM` is peak resident memory since
startup. To stop the server, press `Ctrl+C` in the startup terminal or send
`kill -TERM 12345` with that same PID.

## Manual audio transcription API (Milestone 3.2)

Start the local fihrIA-ASR server above and run the backend as usual. Set these
values in `backend/.env` to override the defaults:

| Setting | Default | Purpose |
| --- | --- | --- |
| `ASR_BASE_URL` | `http://127.0.0.1:8090` | Trusted local llama-server base URL |
| `ASR_CONNECT_TIMEOUT_SECONDS` | `3` | Time allowed to connect to llama-server |
| `ASR_READ_TIMEOUT_SECONDS` | `120` | llama-server HTTP inactivity timeout |
| `ASR_CONVERSION_TIMEOUT_SECONDS` | `30` | FFmpeg conversion timeout |

The full ASR request is capped at the connect timeout plus twice the read
timeout. The endpoint reuses `BI3LI_MEDIA_ROOT` and `BI3LI_MEDIA_FFMPEG`. It
accepts stored MP3 or OGG/Opus audio up to 301 seconds and converts it to
mono 16 kHz PCM WAV in memory without writing a transcription copy to disk.

`POST /api/v1/transcription/attachments/{attachment_id}` takes no body. Use
an existing, ready attachment UUID, a signed-in session cookie, and a trusted
`Origin`. The attachment must belong to the signed-in user. For example, using
the private curl cookie jar from the earlier API examples:

```bash
ATTACHMENT_ID='<audio attachment UUID>'
curl -fsS --cookie "$COOKIE_JAR" -H 'Origin: http://localhost:5173' \
  -X POST "http://127.0.0.1:8002/api/v1/transcription/attachments/$ATTACHMENT_ID"
```

The response contains `text`, `language` (or `null` when absent), and
`processing_duration_seconds` (conversion plus inference). Transcripts are
returned with `Cache-Control: no-store` and are not persisted. A missing or
unowned attachment returns `404`; a pending download returns `409`; a non-audio
attachment returns `415`; invalid or overlong audio returns `422`. An invalid
ASR response returns `502`, an unavailable server or converter returns `503`,
and a conversion or ASR timeout returns `504`.

Run the mock-based unit tests from `backend/` with the virtual environment
active. They do not require llama-server, FFmpeg, or PostgreSQL:

```bash
python -m pytest tests/unit/transcription
python -m pytest
```

## Automatic WhatsApp voice transcription (Milestone 3.3)

From `backend/` with the virtual environment active, apply the migration:

```bash
alembic upgrade head
alembic current --check-heads
alembic check
```

Set `ASR_AUTO_TRANSCRIBE=true` in `backend/.env` and restart the API. The
default is `false`; manual transcription remains available either way.
Start the local llama-server as described above. In a separate terminal from
`backend/`, activate the same virtual environment and start the worker:

```bash
source .venv/bin/activate
python -m app.transcription.worker
```

The API and worker use the same PostgreSQL database and private
`BI3LI_MEDIA_ROOT`. They also use the existing ASR settings above. Press
`Ctrl+C` to stop the worker after its current attempt. If it is interrupted
before saving the result, the job becomes eligible for retry after its lease
expires. The lease is the conversion timeout plus the connect timeout, twice
the read timeout, and 30 seconds. Temporary failures and expired leases allow
up to two retries, after 15 and 30 seconds; invalid audio fails immediately.

Only incoming messages marked as WhatsApp voice notes are queued, and only
after their media downloads successfully while the feature is enabled.
Previously downloaded notes are not backfilled. A note has one transcription
job per attachment. To verify manually, send a voice note from the authorized
WhatsApp test contact and fetch that conversation's message history as its
owner. The audio attachment's `transcription` field should move from `pending`
or `processing` to `completed`, with `transcription_text`, `detected_language`,
and processing duration in seconds. The field is `null` when no job exists.

The API sends `transcription.completed` and `transcription.failed` on the
owner's WebSocket after the final status commits. The event contains the
conversation, message, attachment, and transcription IDs. Fetch history for
the saved transcript or failure reason. Events are not replayed; if the
PostgreSQL listener reconnects, open clients reconnect and refresh history.
Run the mocked backend suite with `python -m pytest` from `backend/`.

## Voice transcripts in Conversations (Milestone 3.4)

Follow the automatic transcription setup above and open the note’s conversation.
The transcript appears below its audio player. The bubble shows when the note
is being transcribed or the transcript is unavailable. Use **Show more** or
**Show less** for longer transcripts and **Show transcript** or **Hide
transcript** for short ones. The copy button always copies the full text.

History loads saved transcripts, and `transcription.completed` and
`transcription.failed` refresh the open chat without reloading the audio
player. For manual verification, send a fresh voice note and keep the
conversation open. Check the live update while playing audio and while
reading older messages, then reopen the conversation to check persistence.
Try an Arabic or mixed Darija transcript and a French transcript, the copy and
expand controls, and the unavailable state. Check the layout at 360, 390,
430, 768, and 1440 px, including with reduced motion enabled.

From `frontend/`, run `npm run lint`, `npm run typecheck`, and `npm run build`.

## Customer intelligence: offline verification

From `backend/` with the virtual environment active:

```bash
python -m pytest -q tests/unit/customer_intelligence
python -m evaluation.run
python -m evaluation.run --replay /path/to/recording.jsonl
```

The offline gate uses the Milestone 4.17 development conversations, reviewed
atomic outputs and deliberately faulty variants. It needs no database, credentials
or network. A failed backend check stops replay. Model label matches and replay
state checks are reported separately. Live evaluation requires separate approval.
For full PostgreSQL worker and simulated delivery checks, run
`python -m evaluation.reliability --offline --output /tmp/bi3li-offline.jsonl`

For extraction and the public Client Fiche only, run
`python -m evaluation.client_fiche --offline --output /tmp/bi3li-client-fiche-offline.jsonl`
from `backend/`. See the [dedicated suite](backend/evaluation/README.md#dedicated-client-fiche-evaluation)
for field-level scores, the offline baseline and the separately authorized live command.

The fiche's **Résumé client** and **Actions et relances** sections use the
validated projection for sales guidance. Salespeople manage tasks and document
statuses manually; no reminder or document status contacts a customer or
determines eligibility. The [Milestone 9.7 gate](backend/evaluation/README.md#milestone-97-sales-assistance-gate)
checks these workflows in isolated PostgreSQL.
from `backend/` with the test dependencies and PostgreSQL tools installed.
See [the evaluation guide](backend/evaluation/README.md) for the contract,
recording formats and interpretation.

### V2 PostgreSQL persistence

From `backend/`, run `alembic upgrade head` to apply revision `71ac3b8f0de2`.
`app.customer_intelligence.persistence.PersistentConversationAnalysis` takes
`get_session_factory()`, `user_id` and `conversation_id`. Submit a V2 completion
with `submit(message, raw, message_id=inbox_message_id)`. The UUID identifies
the owned inbox row; the V2 source handle must stay consistent across revisions.
The projection uses inbox time, including for delayed messages. References must
point to earlier evidence; consent refusals take precedence on timestamp ties.
Start voice transcripts at revision 1 and
increment by one only when the completed transcript text changes.
Use the same `request_id` UUID when retrying `set_manual_city`.

Each delivery commits a receipt and its accepted operations together. `state`
rebuilds the current projection from committed evidence; `history()` includes
superseded revisions and manual changes in commit order. Outbound evidence
requires a `sent`, `delivered` or `read` message. A subsequent failure removes
that message's effects and rechecks dependent operations without rewriting the
receipts. Revision `a367c8f53d12` follows `ce8fb5bf7a31` and adds the nullable
`customer_intelligence_entries.reference_audit` JSONB column. Before starting
the API or workers, run `python -m alembic upgrade head` from `backend/`, then
`python -m alembic current --check-heads` and `python -m alembic check`.
When a local reference is normalized, `reference_audit`
stores the unmodified assistant content and the operation, path and original
alias for each change in the same transaction. Treat this field as private
customer data. It is not used as evidence on reload. The lightweight
`evaluation.run` stays in memory; `evaluation.reliability` uses isolated PostgreSQL.

To rerun the shared acceptance cases and persistence tests, put `initdb` and
`pg_ctl` on `PATH` and run as a non-root user with the virtual environment active:

```bash
python -m pytest -q tests/integration/customer_intelligence
```

The tests create a temporary PostgreSQL cluster on a private Unix socket and
run Alembic there. They do not use the database configured in `.env`. For the
user-owned PostgreSQL installation described above, set these first:

```bash
pg="${XDG_DATA_HOME:-$HOME/.local/share}/bi3li/postgresql"
export PATH="$pg/usr/bin:$PATH"
export LD_LIBRARY_PATH="$pg/usr/lib64${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
```

### Pilotage and the commercial operational queue

Open **Pilotage** (`/pilotage`) from the workspace navigation. The action queue
links to the existing conversation controls. **Activité commerciale** shows
period activity and the current pipeline with drilldowns. The corresponding
endpoints are `GET /api/v1/commercial/actions`, `GET /api/v1/commercial/summary`
and `GET /api/v1/commercial/summary/{metric}`.
Apply `python -m alembic upgrade head` from `backend/` before
starting the API. The projection worker backfills in bounded batches; run
`python -m app.commercial.refresh --max-batches 20` from `backend/` to process
an explicit batch budget. See the [API contract, metric definitions and recovery
commands](docs/commercial-operational-queue.md#incremental-postgresql-projection).

### In-app commercial notifications

Open **Alertes** from workspace navigation or the mobile conversation header.
The notification center shows unread counts and links to existing assistance
and Client Fiche controls. Apply `python -m alembic upgrade head` before
starting the API. The existing commercial worker processes reminders from
PostgreSQL. See the [notification rules](docs/commercial-notifications.md).
See the [commercial verification closeout](docs/commercial-verification.md)
for combined workflow tests, performance measurements, and local deployment checks.

### Install Bi3Li and enable mobile notifications

On Android, install Bi3Li from Chrome’s browser menu. On iOS 16.4 or later,
open the HTTPS site in Safari, use **Share → Add to Home Screen**, and launch
Bi3Li from its new icon. Once signed in, open **Alertes → Notifications sur cet
appareil → Activer**. Each device opts in separately. Signing out or having
the session expire stops push on that session; sign in and opt in again to resume.

From `backend/`, reinstall the backend dependencies and run
`python -m alembic upgrade head`. Configure the optional backend-only
`BI3LI_PUSH_VAPID_PRIVATE_KEY` and `BI3LI_PUSH_VAPID_SUBJECT` variables to
enable delivery. See [setup and smartphone acceptance](docs/mobile-push-acceptance.md)
for key setup, HTTPS requirements and the private test procedure.

### Client fiche API

See the [Milestone 9 closeout](docs/ai/client-fiche.md) for capabilities,
architecture, original evaluation grades and the city safeguard.

`GET /api/v1/conversations/{conversation_id}/fiche` returns the dossier
for the authenticated owner's conversation. Unknown and other users'
conversation IDs return `404`. The response is private (`Cache-Control:
no-store`) and requires neither an extraction job nor an AI provider.

#### Automatic dossier updates

Apply `python -m alembic upgrade head` from `backend/` for revision
`e920749d541c`. The API process starts a dossier worker when DeepSeek is
configured and `DEEPSEEK_ENABLED=true`. It processes eligible inbound text
and stored inbound audio transcripts regardless of the reply-preparation
setting. Both the background ASR worker and manual transcription endpoint
can supply completed transcripts. Media-only messages, captions, and
outgoing messages do not enter this queue. The migration does not backfill
the inbox; new eligible deliveries can queue while DeepSeek is disabled
and will be processed when it is enabled. Opening the fiche never calls AI.

Dossier and reply-preparation workers use the same V3/V2 extraction and
receipts. A PostgreSQL lock serializes extraction within each conversation
across processes; a second caller reuses the committed receipt for the
same source revision. Busy background callers defer without consuming a
retry, and an on-demand analysis returns `409` while another call is in
progress. Incoming messages and revised transcripts keep their evidence
and manual overrides in the existing ledger.

After a ledger write commits, the authenticated WebSocket publishes
`fiche.updated` with `data.conversation_id` and `data.revision`. Clients can
fetch the current fiche on that event and on reconnect. PostgreSQL
notifications are not replayed; the GET response and its revision are
authoritative for recovery.

The durable queue processes each conversation's pending messages in inbox
order. It gives transient failures up to three dossier attempts,
with 10- and 20-second backoff. An interrupted claim is available again
after its two-minute lease. Provider responses that produced a receipt
retain the existing validation rules, including empty and rejected
extractions; the queue does not resubmit those receipts. If the provider
returns a result but the process or database fails before commit, a later
attempt can incur another call. Reply preparation retains its own retry
policy. A delayed transcript is replayed at its original message position;
existing receipts for later turns are not sent back to DeepSeek to fill in
anything the original extraction omitted.

#### Response and evidence

| Response section | Ownership |
| --- | --- |
| `contact` | The WhatsApp contact owns `profile_name` and `phone_number`. These provider values are separate from what the customer says in a conversation. |
| `profile` | First and last name, city, profession and other profile observations belong to this conversation. Two accounts can share a contact without sharing the extracted profile or ledger. The `email` field can contain a source-local token; it is not a resolved address. |
| `opportunities` | Each purchasing plan owns its usage, motivation, timeline, trade-in, decision maker and reported sales stage. Each vehicle interest belongs to one plan and owns its model, trim and preferences. |
| `financing` | Payment method, budget bounds, down payment, monthly payment and duration are listed separately on their recorded plan or vehicle. The API does not fill vehicle fields from the plan, or copy vehicle terms to another vehicle. |
| `qualification`, `sales_progress`, `quotations`, `follow_up`, `unanswered_questions`, `other_events` | Events retain their conversation, plan or vehicle owner. Quotations keep their request and outcome; historical quotes are marked separately from quote status. Follow-up entries are observations, not assigned tasks or permission to contact. |
| `history` | Accepted observations and changes in receipt order, including corrections, clears, resolutions, retractions, older transcript revisions and salesperson edits. Rejected proposals and provider diagnostics are excluded. |

Fields have stable IDs within their owner, and `observation_id` links the
displayed value to its history entry. Cited observations include the inbox
message UUID, source part, revision, verbatim excerpt and message timestamp.
An excerpt offset is returned only when recorded. WhatsApp metadata and
manual edits have no message citation; existing manual edits carry their
recorded timestamp.

`explicit` denotes an assertion admitted by the ledger, not independent
verification. `inferred`, `question` and `planned` preserve the recorded mode.
`unknown` indicates no current value; `disputed` keeps the current value and
links to later conflicting observations in the same scope. `historical`
indicates an observation outside the current projection, such as a superseded,
resolved or retracted item. A supported retraction links to the retracting
operation. `provider_metadata` identifies WhatsApp-supplied identity. A manual
city value or locked null is a `manual_override`; the existing ledger does
not assert that it was independently verified.

#### Manual edits and field history

Apply migration `c4db0f3bc823` with `python -m alembic upgrade head` from
`backend/` before running the API. It adds a nullable manual-edit payload to
the existing intelligence ledger. Existing receipts and legacy city changes
do not need a backfill.

- `GET /api/v1/conversations/{conversation_id}/fiche/fields/{field_id}/history`
  returns `revision`, the current field, and its history. Use the field ID
  returned by the fiche. The history links customer corrections to their
  cited previous values; ordinary extraction receipts may not establish a
  previous value. A salesperson edit records the authenticated owner, edit
  time, reason if supplied, before and after values, and lock state.
- `PATCH /api/v1/conversations/{conversation_id}/fiche/fields/{field_id}`
  requires an authenticated conversation owner and a trusted `Origin`.
  For example, `{"action":"set","value":"Salé","expected_revision":12,"reason":"Corrected during review"}`.
  Use the latest `revision` from the fiche or field history. The version is
  conversation-wide: any intervening ledger write causes `409`, so reload
  before resubmitting an edit. The response returns the updated field history.

`set` locks a salesperson-entered value, `clear` locks an empty value, and
`unlock` removes the lock and restores eligible intelligence. `clear`
and `unlock` take no `value`. Locked fields show underlying intelligence and
link to newer conflicting observations where the ledger establishes them.
City changes are gated separately: `accept_city` and `reject_city` take a
pending `proposal_id`, not a `value`. Unlocking never promotes a pending city.
Financing stays with its existing owner. Manual budget bounds must form a
valid range when set; a later disagreement between a locked bound and
intelligence is flagged without changing either value.

Fields marked `editable` include profile details, existing opportunity and
vehicle facts, financing, qualification details, sales stage, and internal
`next_action` and `follow_up_notes` fields. Manual overrides change the
fiche and its history. They do not create customer evidence, contact
permissions, seller dispatches, appointments, quote outcomes, or a catalog
link. WhatsApp identity and the extracted email token are not editable.

#### Automotive qualification and sales progress

- `quantity` and `intended_usage` can belong to a whole opportunity or one
  vehicle. An unstated quantity stays unknown. Changing a vehicle quantity
  does not recalculate or replace a separately stated plan total.
- `bank_relationship` and `bank_account_activity` are customer reports on the
  conversation profile. `financing_application_status` belongs to an
  opportunity or vehicle; `approval_reported` and `decline_reported` are
  reports, not lender decisions. Only a salesperson can record
  `lender_decision`, with a `verification_reference` pointing to evidence
  independently obtained from a lender. Bi3Li records the attestation;
  it does not itself verify it with a lender.
- `profession` and `eligibility_support` supply customer-stated context. Only
  a salesperson can record `financing_eligibility`, with a reason. Profession
  never sets eligibility automatically.
- `customer_reported_progress` and `salesperson_reported_progress` retain
  separate speaker citations. `sales_stage` is the opportunity's manual CRM
  stage. Older V2 stage observations appear separately as
  `reported_sales_stage`; unlocking the CRM stage never promotes them.

These extraction fields, sales workflow entries and city decisions reuse
the JSONB receipt and manual-edit payloads. There is no migration beyond
the audit, manual-edit and dossier-queue revisions described above.

`POST /api/v1/conversations/{conversation_id}/fiche/sales` saves a salesperson
task or document status using `expected_revision`, an `entry` payload and an
optional existing record `id`. The fiche returns the records and their
history. These mutations do not dispatch anything.

### On-demand DeepSeek analysis

`POST /api/v1/conversations/{conversation_id}/messages/{message_id}/analyze`
uses the authenticated owner's inbox text or completed audio transcript. It
requires the normal session cookie and trusted `Origin`. The backend supplies
chronological context and binds source metadata locally. The default
[V3 extraction contract](backend/evaluation/extraction-v3.md) compiles into the
same V2 evidence checks and ledger. V3 receipts store the raw assistant response
and item-to-operation mapping in the private `reference_audit` column.
Add `?evaluate=true` for the [request, completion, validation and reloaded state](backend/evaluation/README.md#inspecting-an-application-extraction).

Extraction is disabled by default. The server settings are `DEEPSEEK_ENABLED`,
`DEEPSEEK_MODEL` and `DEEPSEEK_API_KEY` in `backend/.env`. The API uses these
settings for both on-demand requests and opt-in automatic reply preparation.
**Working contract for Milestone 9: flat V3 with thinking enabled.**
`DEEPSEEK_EXTRACTION_VERSION=3` selects flat V3; `2` is an explicit legacy
option. The application client sets `thinking.type` to `enabled`. Grouped V3
is experimental and has no application configuration switch. There is no
fallback request on invalid output.

Use the [architecture decision and automotive sales rules](backend/evaluation/v3-ownership-audit.md)
when consuming customer state. Use the validated projection, never raw model
output. A model change does not by itself end a purchase. A payment tied to
one model does not automatically transfer to another. Questions are not
commercial commitments. A callback request is not general contact permission.

**Offline verified; live reliability gate not met.** The six matched extraction
retests produced four clean semantic successes per contract. An opportunity-only
payment expectation also caused a misleading currency failure. The grouped
candidate's extra semantic pass involved a quarantined branch that blocked
automatic review. Preserve the [original results and limitations](backend/evaluation/v3-ownership-audit.md#method-and-original-scores);
neither these extraction retests nor simulated sends establish delivery.
To check the application
path offline, use the PostgreSQL setup above and run from `backend/`:

```bash
python -m pytest -q tests/unit/customer_intelligence/test_v3.py
python -m evaluation.reliability --offline --output /tmp/bi3li-v3-offline.jsonl
```

For separate thinking-mode comparisons, see the [isolated evaluation commands](backend/evaluation/README.md#thinking-mode-comparison).
The [grouped V3 candidate](backend/evaluation/README.md#grouped-v3-candidate) is evaluation-only. Normal extraction still uses the configured flat contract.

## Vehicle resource library (Milestone 5.1)

Apply `alembic upgrade head` from `backend/`. The migration adds three tables
for the library and does not modify customer intelligence or message history.
Library requests require the normal `bi3li_session` cookie; writes also need a
trusted `Origin`. All models, resources, items and previews are private to
their owning user. `customer_facing` marks content suitable for customers;
it does not publish or send anything.

| Endpoint (under `/api/v1`) | Operations |
| --- | --- |
| `/vehicle-models` | `GET` list, `POST` create with `make` and `model` |
| `/vehicle-models/{vehicle_id}` | `GET`, `PATCH`, `DELETE` |
| `/resources` | `GET` search/list, `POST` create with `title`, `category` and optional `vehicle_model_id` |
| `/resources/{resource_id}` | `GET`, `PATCH`, `DELETE` |
| `/resources/{resource_id}/items` | `GET` ordered items, `POST` create a text item |
| `/resources/{resource_id}/items/upload` | `POST` one multipart `file` and optional item metadata |
| `/resources/{resource_id}/items/{item_id}` | `GET`, `PATCH`, `DELETE` |
| `/resources/{resource_id}/items/{item_id}/preview` | `GET` content; add `?download=true` to download |

Omit `vehicle_model_id` on create for a general resource, or PATCH it to
`null` to detach an existing resource. Deleting a vehicle model referenced by
a resource returns `409`; first reassign or detach those resources.
Deleting a resource removes its items and their private media.

Create a text item with `text` and optional `title`, `language`,
`visibility`, and `position`. The same metadata fields are accepted on
uploads. Language values are `darija` (Arabic script), `arabizi` (Latin
script), and `fr` (French); content is stored as entered. Visibility
defaults to `internal`. Items sort by ascending `position` (default `0`),
then creation time and ID; PATCH `position` to reorder. To replace a media
file, upload a new item and delete the old one.

List endpoints accept `limit` (default 50, maximum 100) and `offset`.
Search with `q` on vehicle models (make/model) or resources (title, category,
linked vehicle make/model, and item title/text). Resource filters include
`scope=general|vehicle`, `vehicle_model_id`, and `category` (case-insensitive
exact match). Both resource and item lists accept `kind`, `language`, and
`visibility`. On the resource list, combined item filters must match a
single item. Item kinds are `text`, `photo`, `audio`, `video`, and `document`.

Uploads reuse `MEDIA_DIRECTORY` and the existing content checks and size
limits: JPEG/PNG up to 5 MB, MP3 or supported voice recordings up to 16 MB,
H.264 MP4 (optional AAC audio) up to 16 MB, and PDF up to 100 MB. Ogg, WebM,
and M4A/MP4 voice recordings use the existing five-minute voice validator
and are stored as Ogg/Opus. Previews return plain UTF-8 text or private media
with HTTP range support. PDFs use attachment disposition. As with other
local media, back up the private media directory alongside PostgreSQL.

In the resource editor, **Upload** accepts multiple files per selection.
They are saved as separate content items in the order shown. If an upload
fails, files already confirmed as saved are removed from the upload list.

### Resource Library UI (Milestone 5.2)

Apply the latest migration with `alembic upgrade head`, start Bi3Li as above,
and sign in. **Resources** sits between **Inbox** and **Account**. Vehicle
models now expose `archived` and `cover_id`; `PATCH /api/v1/vehicle-models/{id}`
archives or restores a model. `POST`, `GET`, and `DELETE` on
`/api/v1/vehicle-models/{id}/cover` save, preview, and remove a private JPEG or
PNG cover (up to 5 MB). Archiving retains the cover and linked resources.

Manual checks:

1. Open **Resources → Vehicles**. Create a model with a cover, replace or
   remove it, then archive and restore the model. Confirm that archived models
   do not appear in the new-resource model picker and their resources still open.
2. Create a general resource and one linked to a vehicle. Give them custom
   categories and titles. Search by title or item text and try the vehicle,
   category, content type, language, and visibility filters.
3. Add Arabic Darija, Arabizi, and French text. Verify RTL in the Darija
   editor and preview. Record audio after allowing microphone access, then
   upload an audio file, a photo, a video, and a PDF. Play or preview the
   media and download the PDF. Edit item positions and visibility, then reload
   to verify persistence.
4. Try a bad upload and retry after a connection failure. Use keyboard-only
   navigation and check the layouts at 360, 390, 430, 768, and 1440 px,
   including dialog scrolling with the mobile keyboard open.

### Quick resource selection and sending (Milestone 5.3)

Open **Resources** beside the attachment and microphone buttons in an Inbox
conversation. Expand a resource to browse its customer-facing items. **Insert text**
appends the saved text to your current draft so you can edit it before
sending. To share a photo set, choose **Select all photos** on its resource
card in the picker, then **Send**. This selects customer-facing photos
from that resource across all pages. WhatsApp receives separate photo
messages in one batch. The picker closes and the batch continues as you
use the workspace. New sends in the same conversation wait until the
batch finishes or pauses. A rejected or unconfirmed request pauses the
remaining attachments; use **Check send** for unconfirmed delivery, then
**Resume batch**. **Check send** reuses the original request key. The
existing WhatsApp test-recipient and 24-hour messaging restrictions apply.

Manual checks:

1. In the library, create customer-facing text and media plus an internal
   item. In an Inbox conversation, type a draft and open **Resources**. Try
   search and the model, category, type, and language filters. Confirm the
   internal item is absent, thumbnails and audio previews work, and closing
   the picker leaves the draft intact.
2. Insert saved text, edit it, and send it to the configured WhatsApp test
   recipient. Select several media items and send them; check the message
   order, live delivery statuses, and previews in the timeline. Delete one
   source item in the library and confirm its sent copy still opens.
3. With a test send interrupted, use **Check send** before continuing and
   confirm there is no second message for the same attempt. Check the mobile
   sheet and desktop side panel with keyboard navigation and Escape.

### Favorites, recent items and send history

Apply the latest migration with `alembic upgrade head`. Star a resource from
its details page to find it under **Favorites** in the library and the
conversation picker. Select a vehicle in the picker to remember it for that
conversation. **Recently used** shows items from successful sends; the
picker marks individual items previously sent to the same customer, even
across their conversations. Existing saved-media sends are included.
Text sent before source tracking was added cannot be linked back to the
library.

Archiving a resource or its vehicle hides the affected items from the picker
and blocks new sends from them. The conversation retains its sent messages
and attachments. If a saved text item in a draft becomes unavailable, clear
the draft and insert an active replacement before sending.

For a final manual check, star an item’s resource, select a vehicle, and
reopen the picker after switching conversations. Send from the test
conversation, then verify **Recently used** and the customer’s prior-send
timestamp. Archive the source and confirm its sent copy still opens. Repeat
on mobile with the keyboard visible and try the library as a second user.

## AI-assisted resource recommendations (Milestone 6.1)

Apply the resource description migration with `alembic upgrade head`.
`POST /api/v1/conversations/{conversation_id}/messages/{message_id}/resource-recommendations`
uses the authenticated session, trusted origin, and existing DeepSeek configuration. It
takes no body. The target must be an inbound message with text or a completed voice
transcript. The recommendation is read-only and is not sent to the customer.

```json
{
  "intent": "resource_request",
  "vehicle_id": null,
  "recommended_resource_ids": [],
  "human_assistance_required": false
}
```

`intent` is `resource_request`, `vehicle_comparison`, `ambiguous`, `human_assistance`,
or `other`. `vehicle_id` is one library vehicle UUID or `null` if unresolved, not
in the offered catalog, or comparing vehicles. The resource list contains up to five
ranked resource-group UUIDs. An empty list means no eligible match was selected.
An ambiguous request or a request that needs staff sets the assistance flag; the flag
does not trigger an action. Invalid upstream completions return `502`.

DeepSeek describes each requested deliverable with a topic, vehicle, format, and ranked
candidate IDs. The backend selects the first eligible candidate per deliverable and
deduplicates the results. A candidate must match the requested format and may be vehicle-specific or
generally applicable. A pick that becomes unavailable is dropped during revalidation. Replay files must contain
completions that use the structured requested-items contract.

The model receives the customer turn, a bounded set of recent readable turns and older
text or voice anchors, previously sent vehicle resource references, compact verified V2
signals through that turn, and metadata for up to 60 recent eligible resources.
The library API accepts an optional `description` on resource create and update;
existing resources fall back to their category. Eligibility is checked again before
returning recommendations, including ownership, archives, customer-facing items, and
local file presence for media. Library item bodies and files are not sent to DeepSeek.

**Known limitation:** When a request needs a vehicle but the conversation provides
no vehicle clue, DeepSeek can return an empty `resource_request` with
`human_assistance_required: false` instead of marking it `ambiguous`. An empty
recommendation with no assistance flag may still need clarification.

Offline, from `backend/`:

```bash
python -m pytest -q
python -m evaluation.recommendations
python -m evaluation.recommendations --replay /path/to/completions.json
```

Replay takes a JSON object keyed by the case names in
[`evaluation/recommendations.py`](backend/evaluation/recommendations.py), with raw
completion JSON strings as values. Both evaluation modes use mocked transport and
storage; the built-in fixtures verify backend behavior rather than live model accuracy.

### Recommendations in Conversations (Milestone 6.2)

Choose **Suggest resources** above the composer after receiving a customer message.
Preview an item or use its **Send** button to share it through the existing Inbox
outbox. The panel marks requests that need human assistance. **Browse resources**
opens the manual picker, and dismissing the panel leaves the draft intact.
A new customer message clears the previous suggestions.

Run the mocked frontend tests from `frontend/` with `npm test`.

### Recommendation feedback

Apply the feedback migration with `alembic upgrade head`. **Account → Resource
recommendation feedback** shows acceptance and common replacements for suggestions
made in the last 30 days. The rate divides accepted sets by reviewed sets; suggestions
with no matching resources or no salesperson decision are excluded. Selecting a
resource to send counts as feedback independently of WhatsApp delivery. Choosing any
alternative resource marks the set as replaced. Feedback stores resource and inbox IDs,
without copying messages or transcripts.

## AI-assisted reply suggestions

With DeepSeek enabled, make an authenticated `POST` to
`/api/v1/conversations/{conversation_id}/messages/{message_id}/reply-suggestion`
with no request body. It returns a draft for salesperson review and never sends
a message. `supporting_resource_ids` contains resource group UUIDs. A handoff
for a personalized quote, sensitive decision, or missing approved answer returns:

```json
{
  "suggested_reply": null,
  "supporting_resource_ids": [],
  "human_assistance_required": true
}
```

The model uses the conversation context and verified vehicle evidence through the
selected customer message. For factual replies, it selects an active,
customer-facing library text item that the server rechecks and returns verbatim.
DeepSeek classifies requests and drafts non-factual dialogue; the server does not
independently verify the meaning of free-form drafts.

Reply suggestions use fixed excerpts from `docs/ai/sales-playbook.md` and
`docs/ai/conversation-examples.md` for sales behavior and writing style. The excerpts
are sent to DeepSeek; example values are not commercial facts. `docs/ai/reply-evaluation.json`
is for evaluation only and is never loaded into prompts. Set
`BI3LI_REPLY_SALES_PLAYBOOK_PATH` or `BI3LI_REPLY_DARIJA_EXAMPLES_PATH` in
`backend/.env` to override the corresponding default with an approved UTF-8 file
(up to 16 KiB). Paths can be absolute or relative to `backend/`.

Explicit requests for no further contact can return a null draft and an empty
resource list with `human_assistance_required: false`.

In **Conversations**, choose **Suggest reply** to review and edit the draft.
Preview recommended resources, insert saved text, or select individual
attachments. Review the final selection before sending. Attachments go through
the existing outbox first, and the text does not go out if an attachment send
fails or its status is unconfirmed. New customer messages invalidate the draft;
the send endpoints reject unsent parts of an approved reply if the conversation
has advanced. A human-assistance result leaves the manual composer available.

### Automatic reply preparation

Run `alembic upgrade head` from `backend/` before starting the updated API.
With DeepSeek configured and enabled, turn on **Account → Reply assistance →
Automatically prepare replies**. The setting is off by default and applies to
new messages across the salesperson's conversations. It does not queue a
historical backfill. For voice notes, enable the existing automatic transcription
workflow and run its worker. If a voice note cannot be transcribed, the
conversation shows a human-assistance flag.

Two workers per API process claim PostgreSQL jobs with renewable leases. One
job per conversation groups messages with a three-second quiet period, waits
for pending transcripts, and passes the full unanswered burst to the reply
engine. Bursts above 32 messages or 16 KiB are flagged for human review.
Individual messages beyond the reply engine's input limit also require human
review. A pending transcription keeps the burst waiting until transcription
completes or fails.
Existing intelligence receipts are reused. The workers run the same reply
engine as manual generation, with up to three attempts. Expired leases can be
recovered by another worker. If a process stops after an AI response but before
committing it, recovery may repeat that provider call.

#### Validation and operating limits

| Synthetic workload | AI calls | Preparation p50 / p95 | Queue wait p95 |
| --- | ---: | ---: | ---: |
| 20 concurrent conversations, 10 delayed transcripts, mocked AI | 50 | 7.9s / 11.7s | 2.4s |
| 6 conversations with live DeepSeek, including 2 completed transcripts | 14 | 24.8s / 43.5s | 19.8s |

Preparation is measured from intake to the saved result. Queue wait starts
after the three-second grouping window and after the required transcripts are
available. The two worker slots are shared across conversations, and each worker
extracts evidence for new messages before requesting one reply for the burst.
Live extraction latency can therefore delay other conversations. These small
validation runs are not production capacity estimates. Neither completed run
made duplicate AI calls, and reading prepared drafts made no AI calls.

The inbox reads the saved draft, resource IDs, and assistance flag from
PostgreSQL, and refreshes them over the existing WebSocket. Choose **Review
prepared reply** to edit the draft and preview resources without an AI call.
**Suggest reply** and **Regenerate** still request a new draft. By default sending
requires salesperson approval. Live validation found that a draft can imply
photos or documents are included even when they have only been recommended.
Salespeople should check and edit the wording against the attachments they
actually select.

#### Process unanswered conversations (v1.0.2)

In **Account → Traiter les conversations en attente**, choose **Préparer les
réponses** to update Client Fiches and save drafts in the inbox, or **Répondre
automatiquement** to authorize the eligible sends. Preview is free: it shows
the included conversations, exclusions and a conservative upper estimate at the
current model price. The estimate assumes uncached input, maximum request size
and output, no reused extraction receipts, and one possible recovery attempt.
Actual calls are metered against the existing owner and platform budgets.

Each preview examines up to 300 conversations and admits at most 150. Use
**Voir les conversations plus anciennes** to continue beyond that page.
A preview expires in ten minutes. An approved batch can run for up to one hour, within
the current UTC budget day; a pause or model-price change can require a new
approval. Workers prioritize live reply jobs and limit bulk processing to two
conversations across worker processes, with one active send item per batch.
Cancellation and the owner's emergency stop prevent new batch requests from
being booked; requests already in flight can finish.
After interruption, expired leases can be recovered. Uncertain sends are never
retried automatically.

The batch only includes unanswered live messages. Imported and reconciled
history stays out. Automatic sending still requires an activated Meta or GoWA
test target, the authorized recipient and an open 24-hour window. For GoWA,
select the owned account in **Reply assistance** before activating it.

#### Test-only automatic sending

1. From `backend/`, run `python -m alembic upgrade head` and
   `python -m alembic current --check-heads` with the virtual environment active.
   In `backend/.env`, set `META_AUTO_SEND_TEST_RECIPIENT` to the existing
   `META_AUTHORIZED_RECIPIENT`. Use the Meta-authorized test number with its
   country code. Confirm that `python -m app.cli check-whatsapp` succeeds;
   it checks the configured sender using read-only Meta requests.
2. Restart the existing API process with INFO logging. The two preparation
   workers run inside the API process when `DEEPSEEK_ENABLED=true` and
   guidance and media configuration are valid. For example, run
   `python -m uvicorn app.main:app --host 127.0.0.1 --port 8002 --workers 1 --no-proxy-headers --no-access-log --log-level info`.
   Check for `reply_workers status=ready` and `test_target_configured=True`.
   Use the existing transcription worker too if the pilot will handle voice notes.
3. With sending still off, edit one verified **Customer-facing** library item.
   Under **Approve for automatic sending**, select the intended use and save.
   Start with a greeting, a verified vehicle photo, presentation audio, or a
   standalone informational item. A resource reply sends only one approved item.
4. Enable **Account → Reply assistance → Automatically prepare replies**.
   Customer-initiated replies inside the WhatsApp service window do not need a
   separate opt-in. Explicit opt-outs and unresolved evidence block automatic
   replies. Proactive outreach still requires opt-in and is not part of this pilot.
5. Turn on **Automatically send approved replies** in **Reply assistance**
   only when ready. It applies to new messages on the matching sender and
   test recipient, within the WhatsApp messaging window. Prices, negotiation,
   personalized financing, callbacks, and unclear requests stay manual.

For general model inquiries, the same reply request can list active models
from the salesperson’s vehicle catalog or ask a simple model-selection question.
The backend renders the response from catalog make/model fields and rechecks
the referenced models before dispatch. A catalog entry does not imply stock
availability. Commercial details still require an applicable approved item
or salesperson review.

The dashboard shows the latest 20 automatic sending events and their WhatsApp
statuses. A submitted item must be confirmed delivered before another automatic
send can proceed. Failures and uncertain submissions are not retried. Use
**Emergency stop** in Reply assistance or the stop button in the inbox to pause
automation and continue manually. A WhatsApp request that has already started
cannot be recalled.

In the API's existing INFO logs, `automatic_reply` shows the model decision,
`automatic_send` shows the dispatch outcome or rejection reason, and
`reply_preparation` shows attempt number and processing duration. Look for
`extraction_review` for evidence issue codes and `automatic_send_control` for
operator changes. `deepseek_call` records elapsed time and provider-reported
input, output, and cache token counts per request. Missing usage is logged as
`None`; it does not imply zero consumption. `submitted` means WhatsApp accepted
the request; delivery status arrives separately in the dashboard.

To verify the worker with mocked AI and isolated PostgreSQL, use the same
PostgreSQL test setup described above and run from `backend/`:

```bash
DEEPSEEK_ENABLED=false python -m pytest -q tests/integration/test_reply_preparation.py
```

Run the mocked reply preview browser tests from `frontend/` with
`npx playwright-core install chromium --only-shell` once, then
`npm run test:browser`.

### Customer labels

See the [Milestone 10.6 reliability report](docs/ai/customer-labels-and-assistance.md)
for verification results, the recorded Lumen failure and remaining limits.

From `backend/`, run `python -m alembic upgrade head` to apply revision
`ab867c9431df`. Custom labels belong to the signed-in Bi3Li user. Assignments
are stored on the contact and shared across that contact's WhatsApp threads.

Under `/api/v1`, `GET /labels` lists `{id, name, color, kind, customer_count}`
records, including the immutable amber `system:human_assistance` label named
**Assistance humaine**. Pass `?account_id=…` to count customers in one WhatsApp
account, or omit it to count each customer once across all owned conversations.
Counts are independent of conversation search, unread, and pagination. Accounts
with no matching owned conversations show zero counts. The system label counts
distinct customers with active assistance in that account scope.

Conversation list and detail responses include `labels` with assigned label
definitions. `GET /conversations?label_id=…` combines the label with `account_id`,
`search`, and `unread` before pagination. Changing any filter requires a fresh
cursor. Deleted and foreign label IDs return an empty page.

In Conversations, use the label filter alongside the account and unread filters.
Open **Gérer** to edit the catalog, or **Étiquettes du client** in the selected
conversation to change its contact assignments. The **Assistance humaine** badge
opens the reasons, source messages, and explicit resolution action.

`POST /labels` takes `name` and `color` and returns the created record.
`PATCH /labels/{label_id}` updates either or both fields, keeping the same ID.
Names preserve accents and are unique per owner after Unicode normalization,
case folding, and whitespace normalization. Colors are `slate`, `red`,
`orange`, `amber`, `green`, `teal`, and `blue`.

`PUT` and `DELETE /contacts/{contact_id}/labels/{label_id}` add or remove one
custom assignment idempotently. `DELETE /labels/{label_id}` deletes a custom
label and its assignments. Both operations return `204` on success.

With PostgreSQL tools on `PATH`, verify the API and migration against a private
test cluster from `backend/`:

```bash
python -m pytest -q tests/integration/test_customer_labels.py
python -m pytest -qs tests/integration/test_customer_labels.py -k large_synthetic_inbox
```

### Human assistance

Revision `f18dc86a502e` adds conversation-level assistance state, triggers and
resolution history. Run `python -m alembic upgrade head` from `backend/`.
The migration does not infer assistance from old conversations.

The conversation list and detail responses include `assistance`, either `null`
or an object with `status`, `revision`, opening and resolution timestamps,
resolving actor, and the current or latest episode's typed triggers and message
IDs. Active conversations display `system:human_assistance` in `labels` and match
that label filter. Custom contact assignments are stored separately.

Send `POST /api/v1/conversations/{conversation_id}/assistance/resolve` with
`{"revision": 1}`, substituting the revision reviewed by the salesperson. A
successful resolution or an immediate retry returns the resolved state.
If another request changed the revision, the endpoint returns `409`; nonexistent
or unowned assistance returns `404`. Reading or sending a message does not resolve
assistance. Resolving does not send or retry anything and grants no contact consent.

Run the isolated lifecycle and sending regressions with:

```bash
python -m pytest -q tests/integration/test_conversation_assistance.py
```

To capture desktop and mobile screenshots using only synthetic browser data,
run from `frontend/` with Chromium installed for Playwright:

```bash
BI3LI_LABEL_SCREENSHOTS=/tmp/opencode/bi3li-label-screenshots npm run test:browser
```
