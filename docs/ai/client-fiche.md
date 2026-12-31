# Milestone 9 — Intelligent Client Fiche

**Verification status: offline verified.** The Client Fiche, city safeguard and
manual sales workflow passed isolated PostgreSQL checks. The live extraction
gate did not pass. Automatic city correction remains unverified, and no real
WhatsApp delivery was tested as part of this milestone.

## What the fiche provides

- In Conversations, **Ressources** and **Fiche client** share the existing French
  sidebar. Switching tabs preserves the selected conversation, draft, resource
  search, previews and attachment selection. The fiche uses the existing
  desktop overlay and full-screen mobile layout in both themes.
- Seven collapsible sections show personal information, vehicles and needs,
  financing, qualification, sales progress, follow-ups, and a customer summary.
  WhatsApp identity is read-only and distinct from the conversation profile.
  Multiple opportunities and vehicles retain their own quantity, usage,
  preferences, financing, evidence and history. Historical interests are
  distinguished from active options.
- Editable fields support setting, clearing and unlocking a manual override.
  Field history shows the before/after values, source excerpts, proposal targets,
  salesperson decisions and timestamps. Evidence links return to the inbox
  message, loading older history when needed. An intervening edit causes a
  revision conflict; a refresh does not silently replace an open draft.
- **Résumé client** is derived from the committed fiche and updates as the
  dossier changes. It distinguishes unknown information, unresolved questions
  and salesperson-recorded requests. Cash purchases do not trigger financing
  qualification. Recommendations can suggest confirming a model, clarifying a
  project, preparing a requested quote or planning an authorized callback.
  Reported lender outcomes and customer/salesperson progress are distinct
  from lender verification, eligibility or an authoritative CRM stage.
- **Actions et relances** supports salesperson-managed pending, scheduled,
  completed and cancelled actions, with optional due dates and notes and
  a status history. A scheduled task needs a due date. An open callback needs
  current permission to call, and a callback can be cancelled after withdrawal.
  The document checklist tracks requested, received and manually verified
  statuses. It records status and notes; it is not a document store or a lender
  verification service. Recommendations, tasks and document changes do not
  send messages, place calls or create commercial commitments.

## Architecture and migrations

Flat V3 with thinking enabled remains the extraction contract. It compiles to
the existing evidence validator and V2 ledger; the provider cannot directly
write salesperson annotations. The fiche is a projection from committed
receipts and audited JSONB manual records. Access is conversation-scoped and
`no-store`; mutations use trusted-origin protection and a conversation-wide
expected revision. Sales tasks, document status changes, and city decisions
use this same ledger and revision, rather than another extraction pipeline or
another set of data tables.

The independent dossier worker handles eligible inbound text and completed
inbound voice transcripts even when reply preparation is off. Both workers
share the per-conversation extraction lock and source-revision receipt. Opening
or editing the fiche and computing summaries or recommendations make no
additional model calls. `fiche.updated` is published after commit; the
frontend refreshes the fiche independently of the chat and reloads it on
reconnect. The existing sending eligibility and dispatch safeguards remain in
place.

| Migration | Purpose |
| --- | --- |
| `a367c8f53d12` | Stores private V3 receipt audit data. |
| `c4db0f3bc823` | Adds the manual-edit payload to the intelligence ledger. |
| `e920749d541c` | Adds the independent dossier job queue; current Alembic head. |

The sales workflow and city safeguard reuse the existing payload; they do not
need another migration or a data backfill. Local development `bi3li_db` is at
`e920749d541c`. `alembic check` on the local instance still detects pre-existing
drift (12 legacy tables, 17 indexes and one constraint no longer modeled).
Those objects were left intact. A fresh isolated evaluation database migrates
to head without schema drift. See [local setup and fiche API](../../README.md#client-fiche-api).

## City-conflict safeguard

The public fiche keeps a conflicting city pending even if the model emitted a
correction. Before review, the established city remains visible as disputed and
the summary omits that disputed city. A salesperson’s locked city remains
authoritative and is labeled as a manual override. The existing city history
shows each proposal, the original evidence and the correction target supplied
by the model, if any.

A salesperson can confirm or refuse a specific pending proposal. Confirmation
establishes and locks the city; refusal does not change the visible city.
Decisions retain their actor, revision, timestamp and link to the original
proposal. Unlocking never promotes an unreviewed proposal. A withdrawn source
does not promote the next proposal. The safeguard does not rewrite extraction
receipts, reinterpret language, alter model context or repair an incorrect
historical target. It protects the fiche and its sales summary, not DeepSeek’s
semantic understanding.

## Evaluation record

The [dedicated Client Fiche runner](../../backend/evaluation/README.md#dedicated-client-fiche-evaluation)
grades JSON and V3 compliance, backend acceptance, owned values, corrections,
persistence, final API values and workflow behavior separately. It also records
usage, latency and estimated cost. Each live run below was previously
authorized and used DeepSeek Flash, flat V3 and thinking. Counts are the
**original frozen grades**; independent reviews and safeguard replays are not
replacement scores.

| Live run | Requests | Exact cases | Exact fiche checkpoints | Final exact dossiers | Estimated cost |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original Client Fiche holdout, first attempt | 15/15 | 0/3 | 9/15 | 1/3 | $0.015617616 |
| 9.7 fresh holdout, first attempts | 5/5 | 1/2 | 3/5 | 1/2 | $0.006573372 |
| 9.7 city-correction retest | 5/5 | 0/1 | 1/5 | 0/1 | $0.003203712 |

All requests in these three runs passed raw JSON, contract compliance, backend
acceptance and PostgreSQL receipt reload. No scenario was incomplete. The two
9.7 live splits used $0.009777084 of a shared $0.05 cap. Together they used
23,761 input tokens, 7,319 output tokens (including 6,422 reasoning tokens), and
averaged 3.49 seconds per request. All provider calls were extraction; no live
reply generation, resource selection or dispatch was invoked by this suite.
An earlier completeness-only holdout was stopped by its $0.02 cap: three
requests at an estimated $0.012678624, one finished case (failed), one partial,
and one unrun. It is not counted as a completed holdout gate.

- **Original holdout:** exact extraction precision and recall were both 33/40;
  exact final effective field precision and recall were both 30/35. A separate
  review credited supported wording and ownership alternatives (38/40
  extraction, 35/35 final effective fields), without clearing the city history
  failure. Exact correction precision was 3/5 and recall 3/4.
- **9.7 fresh cases:** exact extraction precision was 11/13 and recall 11/12.
  The strict mismatch combined a shorter equivalent document description and a
  redundant but supported progress observation. All 12 sales checks passed.
- **9.7 city retest:** exact extraction precision and recall were both 2/5.
  The model again treated a bare conflicting assertion as a correction, then
  failed to apply the later corrections. None of the three history checks
  passed. The visible manual override survived, but the underlying city did
  not advance correctly.

Raw archives and holdout reports are stored privately outside Git. The
following SHA-256 digests identify the exact primary recordings without
including responses, messages or customer material:

| Capture | SHA-256 |
| --- | --- |
| Original first attempt | `3559d353f1b9bc3341afceb68a04addd3e4213bcc9699e46c01d93ded4aa81fe` |
| 9.7 fresh first attempts | `ba949610bf89fb98557233bdceda3252e326d7ad89c39c539dd15f74aeb88fec` |
| 9.7 city retest | `63782bcb84cae0f7b1d5c4c04e88b37f86dc3c63c23bc2bb900dce0745100275` |

### Offline results and limitations

The reconstructed suite passes 6/6 conversations, 26/26 API checkpoints,
11/11 history checks and 24/24 sales assistance checks. It covers cash and
financing, unknown versus unanswered information, scope, overrides, tasks,
callbacks and document history. Exact replays of the 15 original completions
and five city-retest completions each pass 12/12 separate city safeguard
checks. Both replays still fail their frozen case gates; the safeguard retains
the evidence and controls the projection rather than correcting the replies.
Reconstruction verifies behavior given expected responses and replay verifies
behavior given recorded responses. Neither shows what DeepSeek will produce
on a new input. At closeout, all 1,212 backend unit tests and 19 frontend unit
tests passed, along with TypeScript and frontend lint. Earlier automated
browser checks covered 360, 390, 430, 768, and 1440 px in light and dark themes
using synthetic data and mock transport.

Existing inbox history is not backfilled. A delayed transcript can invalidate
dependent observations but does not trigger new extraction of later receipts.
Sales guidance is deterministic and limited by validated evidence. It does
not guarantee sales outcomes, correct AI interpretations, customer consent
beyond the recorded channel, or WhatsApp delivery. Live AI validation remains
incomplete, particularly for automatic city corrections.
