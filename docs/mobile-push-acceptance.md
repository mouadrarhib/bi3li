# Milestone 12.7: smartphone acceptance

**V1 handoff:** implementation and automated acceptance are complete. Physical
iPhone and Android installation, native keyboard/safe-area behavior, OS permission,
locked-screen delivery and notification taps are deferred until trusted production
HTTPS is available. Keep production Web Push unconfigured at launch. Use synthetic
events on an isolated workspace for device acceptance; no WhatsApp send is needed.

Run on a physical iPhone (iOS 16.4+ with Safari) and Android phone (current
Chrome). The local automated suite uses synthetic events and a simulated push
transport; it does not prove installation or system delivery on either phone.

For the provisioned Milestone 12.7.1 LAN staging instance, see the
[iPhone staging runbook](iphone-staging-acceptance.md).

## Private HTTPS setup

1. Use a fresh local PostgreSQL database named `bi3li_push_acceptance`, a
   separate media directory, and two synthetic users. Use only a private LAN
   or private VPN HTTPS origin trusted by both phones. A phone's `http://` LAN
   address does not have the desktop `localhost` secure-context exception.
   Keep the API and the built frontend on the same HTTPS origin, including the
   `/api/v1/ws` WebSocket. Add that exact origin to
   `BI3LI_AUTH_CSRF_TRUSTED_ORIGINS` and keep secure cookies enabled.
2. From `backend/`, run `python -m pip install -e '.[test]'`,
   `python -m alembic upgrade head`, and `python -m app.cli create-admin`
   for each synthetic account. Use the new database in both the running server
   and the fixture command. Set `META_OUTBOUND_ENABLED=false`,
   `GOWA_ENABLED=false`, `GOWA_OUTBOUND_ENABLED=false`,
   `GOWA_AUTOMATIC_ENABLED=false`, `DEEPSEEK_ENABLED=false` and
   `ASR_AUTO_TRANSCRIBE=false`. Leave production provider credentials out of
   this environment. Enable no automatic sending settings.
3. Generate a VAPID private key locally and put it in the backend's private
   environment. The command below populates a shell variable without printing
   the key; keep the same key across restarts during the test. Set
   `BI3LI_PUSH_VAPID_SUBJECT` to `mailto:` followed by a monitored email
   address, then launch the API with both settings. An unconfigured or invalid
   key disables push. Never place the private key in frontend settings.

   ```bash
   export BI3LI_PUSH_VAPID_PRIVATE_KEY="$(python -c 'from base64 import urlsafe_b64encode; from cryptography.hazmat.primitives.asymmetric import ec; key = ec.generate_private_key(ec.SECP256R1()); print(urlsafe_b64encode(key.private_numbers().private_value.to_bytes(32, "big")).decode().rstrip("="))')"
   ```

   The backend needs outbound HTTPS access to the platform push service (Apple
   Web Push on iOS; Chrome's built-in push endpoint on Android, with no Firebase
   project or SDK). The phone also needs internet access
   for the push service and access to the private HTTPS origin for the lookup.
   No public deployment or inbound webhook tunnel is needed.

## Acceptance steps on each phone

| Check | Steps and expected result |
| --- | --- |
| Install | In Safari, use **Share → Add to Home Screen** (enable **Open as Web App** if offered); in Chrome, use **Install app** or **Add to Home screen**. Launch from the Bi3Li icon. The app opens standalone in Inbox; the icon is legible and not clipped. |
| Layout and keyboard | Open Inbox, a chat, Client Fiche, Resources and Pilotage. Check the bottom navigation and system safe areas. Open the keyboard in the chat composer, a Fiche edit and the resource search. The active control and its actions remain reachable; dismiss the keyboard and rotate once. Text entry does not send a message. |
| Permission and opt-in | Sign in as A. Open **Alertes** and verify no OS permission prompt appears until tapping **Activer**. Deny once and check that the app explains the blocked permission. Clear or change it in the OS/browser settings and explicitly opt in. Verify account B or a second installation remains opted out. |
| Incoming message | With the installed app backgrounded or the screen locked, run `python -m tests.push_phone_fixture a@example.test message` from `backend/`. Expect one generic **Nouveau message WhatsApp** alert. Tap it with the app still signed in: the synthetic conversation opens. Repeat once with the app closed rather than backgrounded. |
| Human assistance | Run `python -m tests.push_phone_fixture a@example.test assistance` while the app is backgrounded. The alert opens the assistance control in that conversation; no customer name, number, message, or reason appears on the lock screen. Resolve this synthetic episode before repeating. |
| Callback and overdue action | In the synthetic Client Fiche, schedule a callback and give a different pending commercial action a due time in the next few minutes. Background the app before the deadlines. Each alert opens its own Client Fiche action. An unauthorized callback remains blocked in the Fiche; no call, message or follow-up is initiated. Reading or editing the reminder title should not produce a second push. |
| Revoke and switch accounts | Disable mobile alerts for A, then generate another synthetic incoming message. It appears after refreshing Inbox, without a system alert. Re-enable, generate another alert, then sign out of A and sign in as B. B must not receive new alerts for A, and tapping a stale alert (if still shown by the OS) must not open A's conversation. Signing back into A requires opting in for the new session. |
| Offline privacy | With the installed app offline, relaunch or reload it. It must not load previously opened conversations, Fiches, resources, or reports from the service worker cache. Only public icons may appear in Cache Storage. Return online and confirm normal navigation. |

Run delivery checks within the session's inactivity window (30 minutes by
default). Once the session expires, the server will stop sending and resolving
that session's alerts. The OS can retain an alert that was already delivered
before revocation. Record the OS/browser version, device model, check outcome
and elapsed delivery time without capturing any real user data.

## Automated checks

- Backend: `python -m pytest -q tests/unit/notifications tests/integration/test_mobile_push.py tests/integration/test_commercial_notifications.py` from `backend/`. The integration tests start a private PostgreSQL cluster and replay synthetic Meta and GoWA payloads. The Web Push transport is simulated.
- Frontend: `npm run build` then `node --test tests/browser/client-fiche.test.mjs` from `frontend/`. Chromium exercises the install files, worker behavior, preferences, notification navigation and layout widths. Actual install UI, OS notification permission, lock screen delivery and native keyboard behavior still require the physical checks above.
