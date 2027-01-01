# Milestone 12.7.1 — iPhone staging handoff

**V1 status:** physical iPhone and Android acceptance is deferred until trusted
production HTTPS is available. Use the [device checklist](mobile-push-acceptance.md)
on an isolated synthetic workspace. Do not use customer data, production
credentials or a real WhatsApp send for these checks.

The earlier private staging preflight verified trusted local TLS, the service
worker, authenticated WebSockets, synthetic Meta and GoWA replay, protected
Opus playback and transcripts in Chromium, assistance and callback
publication, cross-account denial, and logout. Simulated delivery checked
duplicate suppression and subscription revocation. Apple endpoint TLS
reachability did not verify delivery to a phone.

For a future device test, install from the trusted HTTPS origin, open the Home
Screen app, sign in to a synthetic account with MFA and opt in via **Alertes →
Notifications sur cet appareil → Activer**. Test locked and closed delivery,
generic previews, tapping to open the correct record, playback, keyboard
reachability and session revocation. Record device/OS, pass or fail and observed
delivery time. Remove any private staging trust profile after the test.

WebKit sign-in requires the same-origin referrer policy used by Caddy so that
same-origin writes satisfy the exact-origin check. Do not bypass a TLS warning
or change that origin check to complete a test.
