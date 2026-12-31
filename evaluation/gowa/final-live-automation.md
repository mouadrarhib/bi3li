# Milestone 12.6.7 — Final GoWA live verification

**Status: Real WhatsApp verified for the approved vehicle-photo case.**
Three fresh incoming media items were also verified. The paired `eval-a`
session and its authorized personal recipient are unchanged.

## What to send from the authorized personal number

1. Send a fresh WhatsApp voice note to `eval-a`: “Bonjour, ceci est le test
   Bi3Li douze six sept.”
2. Send a new photo with the caption `m1267-photo`.
3. Send a synthetic PDF as a document named `bi3li-1267-test.pdf`.

Wait for the evaluator to confirm the media results and say the automation
test is ready. Then send this **once**, to the same chat:

> Bonjour, envoyez-moi les trois photos du véhicule Synthetic vehicle de Bi3Li Lab, s’il vous plaît. m1267-photos

Keep the receiving chat open to observe the three photos. If the response is
missing or incomplete, report what appeared; do not resend the request.

## Media evidence

Use the original signed staging bridge arrivals after the frozen media
baseline. Correlate new provider and Bi3Li message IDs with authenticated
WebSocket frames. Check that anonymous downloads are denied and authenticated
downloads match the recorded byte lengths and SHA-256 hashes. Verify photo
rendering, PDF download, voice playback, and the locally generated transcript
in the browser. The local transcription endpoint uses fihrIA-ASR; DeepSeek
and automatic sending stay off. Prior imports or replays do not count.

### Observed fresh media

| Item | Bridge arrival to authenticated WebSocket | Browser result |
| --- | ---: | --- |
| Voice note | 55.0 ms | Protected OGG matched the fresh hash and played; duration 3.73 s |
| Photo | 93.4 ms | Protected JPEG matched the fresh hash and rendered |
| PDF | 42.8 ms | Protected PDF matched the fresh hash and downloaded |

All three live webhooks returned HTTP 204 on attempt 1. Each message appeared
once in two reads of the persisted inbox, including after a browser reload.
Anonymous downloads were denied. No delivery was replayed to induce a
duplicate; the check observed zero duplicates on the three live deliveries.
The uploaded PDF arrived under a different filename from the suggested one.

The existing automatic transcription worker processed the stored voice note
once, in **3.00 s**, using local fihrIA-ASR, and its Darija transcript was
visible after refresh. The note arrived with automatic enqueue disabled, so
the evaluator placed that one stored attachment in the existing queue; this
verifies worker execution, not automatic enqueue on live reception. The
transcript's accuracy against the actual speech was not independently graded.

## One-shot automation preparation

The private staging snapshot `bi3li_stage_1267_auto` was taken before the
fresh-media test and migrated to head. It keeps the same account, recipient,
consent state, resource library and earlier conversation history. It does not
alter the main staging inbox. Keeping the fresh media in the original inbox
avoids asking the automatic worker to ignore unanswered media or to bypass
the existing burst checks.

The frozen expected action is all three approved JPEGs from **Staging
vehicle photo set**, for **Bi3Li Lab Synthetic vehicle**, with no text or
caption. The preparation checks matched the three fixture hashes and the
authorized recipient. The photo gate's offline parser accepted all three
fixtures and rejected a substituted recipient, caption or changed file.

For the armed window, route the existing staging API/observer to the private
snapshot while keeping background DeepSeek and API outbound disabled. Use the
same `eval-a` device and webhook; rotate only its scoped API key, temporarily
adding send permission. The one-shot worker uses the existing extraction,
Client Fiche, preparation and dispatch services. It only processes the exact
new signed request and makes at most one extraction and one decision call.
The private PostgreSQL ledger enforces the shared **$0.02** cap using
conservative peak rates. The worker checks the Client Fiche vehicle and exact
three-item selection before opening the photo-only egress gate. An unexpected
result stops the test. The egress gate also enforces the recipient, fixture
hashes and durable one-use claims, with a short expiry.

After the attempt, close the egress gate and disable the worker's activation
and AI policy immediately. Restore the `eval-a` key to read-only, the regular
loopback GoWA URL and the original staging inbox. Capture the original GoWA
delivery receipts, provider IDs, browser status, ledger token counts and
latency. Report delivery only for IDs with observed evidence. An uncertain
submission is never retried. Keep all private manifests and captures under
the ignored staging `milestone-1267/` directory.

## Observed real automatic delivery

On December 31, 2026, the authorized handset's exact request reached the
Bi3Li WebSocket **107 ms** after the signed bridge arrival and became visible
in the inbox after **401 ms**. DeepSeek returned one extraction and one
automatic decision, both on the first attempt. Bi3Li recorded Client Fiche
revision 1 with the evidence-backed **Synthetic vehicle** model linked to
the approved catalog entry. The browser received the Fiche update at
**12.88 s** from arrival.

The automatic decision selected all three approved JPEGs. Each hash crossed
the gate once, with no text or caption. Three unique provider IDs received
**3/3 delivery receipts and 3/3 read receipts**. The three messages and their
resource links persisted and all delivery/read statuses reached the browser
over WebSocket. From bridge arrival, delivery took **15.97 s**, **16.71 s**
and **18.23 s**; the last read update reached the browser by **18.80 s**.
The worker itself took **12.08 s**, excluding the pre-worker staging wait.

DeepSeek used **6,899 input** and **1,626 output tokens** (**8,525 total**),
including 5,760 cached input tokens and 1,441 reasoning tokens in the output
count. Extraction took **7.50 s** and the decision took **0.65 s**. The
ledger booked **$0.002327460** at peak rates; the usage-based estimate at the
published off-peak tariff is **$0.001163730**. The maximum shared
booked-plus-reserved exposure was **$0.013397100** against the **$0.02** cap.

There were no failures, retries, duplicate sends, additional scenarios or
outgoing text. The worker deactivated, the egress gate closed, the device
key returned to read-only, and the normal staging inbox was restored at
**22:25:30 UTC**. This is one live case, not a full unseen-suite reliability
result.
