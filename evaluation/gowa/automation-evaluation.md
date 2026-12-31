# Milestone 12.6.6 — GoWA intelligent automation

**Status: Offline verified.** The automation migration was applied only in
disposable test clusters. The paired staging account remains read-only, with
DeepSeek and both outbound transports disabled.

## Offline evidence

- **1,271 unit tests** and **36 isolated PostgreSQL integration tests** passed.
  Signed GoWA webhook tests verified that a replay creates no duplicate jobs,
  the linked phone's same-second reply blocks preparation without blocking
  customer extraction, and the Client Fiche retains the verified customer city.
  A synthetic GoWA voice note went through verified download, audio conversion
  and the shared transcription worker with a fixed ASR response; the
  transcript then queued Client Fiche work and reply preparation.
- GoWA passed **10/10** cases with reconstructed DeepSeek completions;
  Meta passed **10/10** replaying the same saved completions. The same five
  eligible cases produced the expected replies and selected the expected
  resources (**5/5** for both checks on each provider). The comparison covered
  an approved greeting, showroom information, the full approved vehicle
  gallery, a corrected vehicle request in a transcript, preparation with
  sending off, price/stock handoff, consent withdrawal, an unauthorized
  recipient, a manual emergency stop, duplicate prevention, and a timeout
  that stopped the gallery after an uncertain submission.
- Both runs made 10 simulated transport submissions, including one uncertain
  attempt each. Both stored 14/14 extraction receipts. There were zero
  unauthorized submissions, duplicate submissions or unapproved outgoing copy.
  Photo IDs and order, decision outcomes, persisted delivery states, assistance
  reasons, and withdrawal results matched across providers. Neither run
  contacted DeepSeek or WhatsApp. The tapes are synthetic completions saved for
  replay, not captures from real DeepSeek.
- A wider replay of 44 existing cases (overlapping with the focused check)
  passed **44/44** on each provider, with **26/26** eligible responses and
  **26/26** resource selections. Both made 65 simulated submissions, with
  zero unauthorized submissions, duplicates or unapproved copy. The
  Meta-only definitive rejection case was outside this paired comparison.
  On the first GoWA run, the disposable ledger's aggregate budget stopped the
  worker in case 13 after 12 passes; the remaining 31 cases did not run.
  The retest gave the synthetic suite a separate aggregate allowance while
  preserving its per-owner limits. That change applies only to the evaluator's
  disposable database, not private AI administration or the live run cap.

## Fresh media in private staging

From the previously authorized personal number, send to `eval-a`, in order:

1. A new WhatsApp voice note: “Bonjour, ceci est le test Bi3Li douze six six.”
2. A new synthetic image with caption `m1266-image`.
3. A synthetic PDF as a document named `bi3li-1266-test.pdf`. The existing
   synthetic `test-document.pdf` fixture can be copied under that name and
   uploaded as a new message.

In the [staging inbox](http://127.0.0.1:5178/conversations), correlate the three
new provider IDs to three visible inbound rows, then refresh and confirm one
row per ID. Check an anonymous download is denied and authenticated downloads
match the fresh webhook sizes and hashes. Start the voice player and confirm
playback moves; run local transcription and compare the result to the spoken
phrase. Verify the image preview and PDF download. Use only new signed
notifications. Keep the device key read-only and leave DeepSeek and outbound
disabled.

**Result:** Pending handset input. No new voice, image or PDF webhook reached
the staging bridge during the milestone check. The prior milestone's media
replay is not counted.

## Approved live AI run — first attempt

On December 31, 2026, both approved cases passed on the first attempt with
live DeepSeek Flash and simulated GoWA. No other cases ran, no calls were
retried, and no real WhatsApp dispatch was enabled.

| Case | Client Fiche and automatic decision | Simulated submissions | Workflow time |
| --- | --- | ---: | ---: |
| `harbor` | Customer evidence linked Brume 2 to the correct catalog entry; selected all three approved photos, in order | 3 | 3.91 s |
| `cost-fr` | Customer evidence linked Boréale and recorded the pricing request; Assistance humaine recorded `pricing_or_negotiation` | 0 | 7.04 s |

All four API calls completed: 8,509 input tokens (6,912 cache hits) and 1,955
output tokens (1,717 reasoning tokens included), 10,464 total. Extraction
and decision latencies were 2.294 s and 0.454 s for `harbor`, and 6.094 s
and 0.376 s for `cost-fr`. There were no failures, duplicate submissions,
unauthorized submissions or unapproved outgoing copy.

The published off-peak tariff applied to the reported usage gives
**$0.001433286** (not an invoice figure). The private administrator ledger
booked **$0.002866572** at peak rates for conservative accounting. The
greatest shared booked-plus-reserved exposure was **$0.014282436**, under
the **$0.05** cap. Each reservation reconciled against reported usage.
The local application database had no evaluation administrator or AI
policy tables, so the run used a separate private billing database with
the normal administrator and budget checks.

The frozen expectations, first-attempt completions, and billing ledger
are preserved outside Git under `.live/automation-evidence/bi3li-1266-live-first/`.
These two cases passed the live check; the full unseen-suite reliability
gate remains unverified.
