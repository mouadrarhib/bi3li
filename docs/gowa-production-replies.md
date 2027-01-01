# GoWA production automatic replies

Production replies are separate from the single-recipient test pilot. They
reuse the existing preparation, Client Fiche, resource approval and dispatch
pipeline. Production authorization applies to new customer-initiated,
one-to-one messages on the selected owner's GoWA account. It does not enable
bulk sends, history replay, or unrestricted manual sends. Only phone
identities learned from signed intake for that account qualify. Missing or
ambiguous telephone identities, active human assistance, closed threads,
withdrawn consent, already-answered turns and turns outside the 24-hour
window are blocked. A model draft is not permission to send.

## Before requesting activation

1. Verify encryption at rest for live storage and complete an isolated restore
   from an independent encrypted backup. Review the customer notice, data
   retention and approval to send the necessary conversation content to
   DeepSeek. The current local Docker pilot does not yet meet these gates.
2. Keep the existing GoWA device and volume. Confirm the signed webhook target
   and signing secret for the exact owner-bound slot. Configure a private HTTPS
   GoWA origin with a certificate trusted by the backend container. The
   management-only HTTP origin is deliberately incompatible with sending.
3. On that already-paired slot, provision a separate key scoped to **only**
   `whatsapp:read` and `whatsapp:send` for the same device. Put it in
   `production_send_api_key` and set `production_auto_send: true` in that
   private `GOWA_DEVICES` entry after the operator approves staging the
   configuration. Keep the existing `api_key` and `webhook_secret` separate.
   Check the provider's key scopes directly: the app's read-only connection
   probe verifies device and linked identity, and does not prove send scope.
   Do not replace the paired session, scan a QR code, or import history.
4. Load the API key as a private backend secret; configure `DEEPSEEK_MODEL=deepseek-flash`.
   Do not put the key in a frontend setting, logs, or Git. In private AI
   Administration, publish pricing and enter approved **positive platform and
   owner daily/monthly caps**. Reuse the existing atomic reservation and
   settlement ledger; no budget is inferred or enabled by this feature.
   [Official DeepSeek prices](https://api-docs.deepseek.com/quick_start/pricing/)
   checked on January 1, 2027, per million tokens:

   | Flash | Cached input | Uncached input | Output |
   |---|---:|---:|---:|
   | Peak (use these rates for conservative reservations) | $0.006 | $0.30 | $1.20 |
   | Off-peak | $0.003 | $0.15 | $0.60 |

   The corresponding peak entries in the nanodollars-per-token price fields
   are `6`, `300` and `1200`. Recheck before publication.

## One controlled live activation window (requires separate approval)

1. Record the exact business slot, approving owner, time window, provider
   scopes, four spending caps and stop conditions. Do not proceed if customer
   intake, DeepSeek charges or eligible customer delivery are outside the
   approval. A production window can send to **any eligible new inbound
   customer** for the selected account; the single-recipient pilot remains
   available if only a single destination is approved. Do not run paid
   validation or send a live probe as part of preparing this change.
2. During the approved window, apply the staged server settings for the
   selected device (`GOWA_ENABLED`, `GOWA_OUTBOUND_ENABLED`,
   `GOWA_AUTOMATIC_ENABLED`), enable DeepSeek and reply preparation, then check
   the production readiness panel. A recovery hold blocks authorization.
   Configuration alone never creates owner authorization.
3. Sign in with the owner’s authenticator, select the masked sending account,
   confirm the production scope, and choose **Authorize production replies**.
   Observe new inbound processing, delivery outcomes, budget ledger and
   assistance handoffs. Real WhatsApp delivery verification is a separate
   explicitly approved activity. Stop on any unexpected dispatch, unsettled
   provider outcome, duplicate, or billing discrepancy.
4. End the window with **Emergency stop**, verify authorization is cleared,
   and turn off the server's automatic/outbound flags if sending is finished.
   Treat ambiguous delivery as unresolved; reconcile it before resuming and
   never retry it blindly. Use a fresh owner authorization to resume.
