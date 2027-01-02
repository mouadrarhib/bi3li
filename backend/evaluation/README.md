# AI reliability evaluation

The [frozen decision, sales rules and evaluation defects](v3-ownership-audit.md)
apply to all comparisons. Flat V3 with thinking enabled is the application
baseline. Keep semantic correctness, wire compliance, backend acceptance,
automatic eligibility and observed delivery separate. Do not reinterpret a
historical score when a rubric defect is discovered.

Store local captures, manifests, raw provider exchanges, database dumps and
private customer material outside Git. Use private output paths. Only reviewed,
synthetic fixtures belong in the test suite; never copy a real inbox, phone
number, credential, transcript or attachment into a regression case.

## PostgreSQL worker and simulated WhatsApp

From `backend/`, use the repository's Python test environment and PostgreSQL
tools (non-root `initdb` and `pg_ctl` on PATH or the documented user-local
distribution). Each command creates a private socket-only temporary cluster,
runs migrations, and creates private temporary synthetic media. No configured
database, production guidance files, customer inbox, Meta account or media directory
is needed. Use new output paths outside Git. Reports are exclusive-create, mode 0600.

```bash
source .venv/bin/activate
python -m evaluation.run
python -m evaluation.recommendations
python -m evaluation.reliability --offline --suite all --output /tmp/bi3li-offline.jsonl
python -m evaluation.reliability --replay /tmp/bi3li-offline.jsonl --output /tmp/bi3li-replay.jsonl
python -m evaluation.reliability --offline --case implicit --case stale --output /tmp/bi3li-focus.jsonl
```

The first two commands retain the in-memory V2 and mocked recommendation gates.
The new runner reuses `compare`'s PostgreSQL discovery and response adapter, the
integration cluster, inbox factory, recommendation examples and reconstructed
[V3 extractions](extraction-v3.md). Original V2 tapes still select V2 from the
recorded request. It stages committed inbound messages or **completed transcripts**,
increments the inbox version and enqueues real preparation jobs. It invokes
`process_next_preparation` synchronously, bringing debounce/backoff deadlines
forward. Manual mode invokes analysis and `suggest_reply` directly. The worker
uses the application's extraction, validation, persistence, context, catalog,
eligibility, reservation, file retrieval, gallery and sending services. Only
synthetic test settings and an HTTP mock are supplied to `WhatsAppCloudClient`.
The mock identifies each actual PNG in the multipart upload, then records which
upload was referenced by each message. It can reject or time out on the second
photo. No webhook, asynchronous scheduler, wall-clock delay, or delivery receipt
is being tested. No speech recordings are bundled. The transcription unit suite
(`python -m pytest -q tests/unit/transcription`) is a separate plumbing check;
when authorized synthetic speech is available, test the existing transcription
pipeline separately against its reference transcript. Do not count transcript
fixtures as speech recognition results.

Use `--provider gowa` to run selected reply or gallery scenarios with the real
GoWA adapter over a simulated transport in disposable PostgreSQL. Prepare a
GoWA report and run `--provider meta --replay <report>` to compare using the same
completions. The Meta-only `partial` fixture is excluded from GoWA comparisons:
an ordinary GoWA HTTP send error does not prove rejection. The provider
integration tests separately exercise signed intake, replay and voice
download/transcription scheduling. See the
[GoWA automation report](../../evaluation/gowa/automation-evaluation.md).

### Authorized DeepSeek runs only

Use `DEEPSEEK_MODEL=deepseek-flash` and `DEEPSEEK_API_KEY` in the local backend
environment or `.env`. Confirm Flash peak pricing before authorizing a run.
An authorized paid run also needs `DEEPSEEK_ENABLED=true`, an enabled platform
policy with limits and an active model price, and
`DEEPSEEK_EVALUATION_OWNER_ID` for an active administrator in the configured
application database. The billing ledger is separate from the disposable
workflow database; a platform stop takes precedence over the run cap.
No live execution in CI. `--live` **and** an explicit attempt label are required.
Choose the applicable command; each invocation has its own cap. Run unseen first
for a separate holdout measurement, or select `all` for a single combined run.

```bash
python -m evaluation.reliability --live --attempt first --suite unseen --max-usd 0.05 --output /tmp/bi3li-unseen-first.jsonl
python -m evaluation.reliability --live --attempt first --suite regression --max-usd 0.05 --output /tmp/bi3li-regression-first.jsonl
python -m evaluation.reliability --live --attempt first --suite all --max-usd 0.05 --output /tmp/bi3li-all-first.jsonl
```

Target `gallery`, `reply` or `safety` for a development subset, or repeat
`--case NAME`. `all` includes regression, the 15-case holdout (`unseen`) and the
six earlier holdout cases (`previous`). Report the latter as retests. The original
15 cases are no longer fresh for subsequent prompt development after exposure.
Live evaluation runs the worker once per case without automatic retries.
Provider-fault injections listed in
`scenarios.INJECTED` are offline-only; always run offline coverage too. Do not
label previously attempted cases as first attempts. Keep the original report
and use `--attempt retest` and a fresh path for a separately authorized retest.
For free replay of captured calls:

```bash
python -m evaluation.reliability --replay /tmp/bi3li-unseen-first.jsonl --output /tmp/bi3li-unseen-replay.jsonl
python -m evaluation.reliability --replay /tmp/bi3li-unseen-first.jsonl --raw-control --output /tmp/bi3li-unseen-raw.jsonl
```

`--raw-control` is offline-only. It disables just the bare-alias canonicalizer in
the evaluation process. Both passes use the same recorded completions, including
later replies; this measures downstream effects, not how a model might respond to
different context. `clean_extractions` counts receipts with no issues. `semantic_exact`
requires the frozen catalog links and the applicable scoped inquiry, comparison,
contact withdrawal or showroom inquiry. These checks do not grade every free-text
attribute. Persisted receipt counts include rejected extractions; compare operation
counts and the reloaded projection separately. Incomplete runs are not successful.

Only use this runner's synthetic reports. Replay checks frozen inputs, outcomes,
stage, retry and call counts, then regrades actual backend behavior in a fresh
cluster. Select completed cases with `--case` for an interrupted tape. No
credentials, response headers, reasoning content or media bytes are recorded.
The workflow report also records `assistance_reasons` from committed triggers.
These are separate from the established dispatch grades. The conversation
assistance integration tests freeze expectations for actionable requests,
non-activation and successful sends with an existing active request.
`reconstructed` is hand-authored (including the legacy malformed benchmark);
`captured` is a live provider run; `replay` retains source provenance. The
`tests/unit/customer_intelligence/fixtures/deepseek_*_20261230.json` files contain
selected unedited synthetic completions from the first run and contract retest,
not full worker reports. Never import private conversations.

The default $0.05 limit is shared across all cases and retries in a run. At
$0.006/$0.30/$1.20 per million cached input/uncached input/output tokens, reserve
every request byte plus 2,048 overhead as uncached tokens and the entire output
allowance before each HTTP request. Reconcile with reported usage, including
cache hits and reasoning within output; retain the reservation on missing usage.
These are estimates, not billing data. A cap stop is nonzero and incomplete;
the cap may not cover all cases. Never automatically resume or raise the limit.

### Client fiche completeness

The [frozen completeness fixtures](completeness.py) separate **two development
cases (five turns)** from **three held-out cases (seven turns)**. The latter
have no reconstructed replies and are excluded from `--suite all`. Do not
use them as prompt examples. The runner uses flat V3 with thinking enabled,
the production admission and persistence path, then grades freshly reloaded
PostgreSQL state. It compares values, owners and source turns, and rejects
unexpected measured facts such as a guessed quantity. This suite only
extracts evidence; it prepares no replies and makes no dispatches.

```bash
python -m evaluation.reliability --offline --suite completeness --output /tmp/bi3li-completeness-offline.jsonl
```

Only after separate authorization, set `AUTHORIZED_USD_CAP` to the approved
budget and run the complete held-out suite with a new private output path:

```bash
python -m evaluation.reliability --live --attempt first --suite completeness-unseen --max-usd "$AUTHORIZED_USD_CAP" --output /tmp/bi3li-completeness-first.jsonl
python -m evaluation.reliability --replay /tmp/bi3li-completeness-first.jsonl --suite completeness-unseen --output /tmp/bi3li-completeness-replay.jsonl
```

For a budget-stopped recording, add `--case NAME` for each case present in the
JSONL. This includes the partially recorded case; replay stops at the same
request boundary without contacting DeepSeek. Leave unrecorded cases out.

The scorer requires at least 95% exact held-out cases (3/3 for this suite),
complete coverage and zero dispatches. Record first attempts and separately
authorized retests in different files. The existing unseen workflow suite
still supplies the eligible-response, resource-selection and dispatch gates;
the extraction-only suite has no eligible response denominator.

### Dedicated Client Fiche evaluation

`evaluation.client_fiche` is separate from the completeness and reply workflow
suites. Its [versioned cases](fiche_cases.py) start with empty customer state
and cover French, Arabic, Darija and Arabizi. There are six reconstructed
development conversations (26 turns) and three original live holdout
conversations (15 turns, with no reconstructed completions). Keep the holdout
out of prompt tuning; keep the first capture separate from any retest.

The runner stages committed synthetic messages, explicitly enqueues incoming
text into the production dossier queue, and runs the real worker once per
customer turn. Scripted seller messages are already present in the synthetic
inbox and use on-demand extraction. This tests dossier processing after
enqueue, not webhook intake. The runner uses a private migrated PostgreSQL
cluster, reloads committed receipts and state, and calls the real FastAPI fiche
GET and PATCH routes with an injected synthetic user. It constructs no reply,
resource selection or WhatsApp dispatch client and blocks any non-extraction
DeepSeek request before transport.

```bash
# From backend/, using the existing virtual environment:
python -m evaluation.client_fiche --offline --output /tmp/bi3li-client-fiche-offline.jsonl
python -m evaluation.client_fiche --replay /path/to/client-fiche-first.jsonl \
  --output /tmp/bi3li-client-fiche-recorded-replay.jsonl
```

The first JSONL row freezes the inputs and expectations, including a SHA-256
fingerprint. Each case records raw JSON, strict flat V3 compliance, backend
admission, PostgreSQL reload, and the API checkpoints and final fiche. Precision
and recall are reported as `[correct, predicted]` and `[correct, expected]` for
every field and category. A zero denominator means no coverage in that dimension.
Exact scoring matches owner, value, source turn and evidence status or correction
target; value and ownership are also scored separately. Text labels are exact;
equivalent numerical MAD values compare equally. Missing and unexpected admitted
observations are listed individually. Raw items rejected by the backend remain in
the capture and acceptance data, without getting semantic credit. Conflict and
manual-override checks inspect the API's linked history and hidden-by-override
automatic value. Offline usage is unavailable, and offline timings measure local
reconstruction and processing only.

The financing holdout also reports a supplemental reviewed-wording score for
two adjudicated text variants. It requires the same field, owner, source turn
and evidence status. The strict results and pass criteria still use exact
values.

The command exits nonzero on an incomplete or mismatched run. The holdout
target is at least 95% exact cases (3/3 at this size). Replay requires the
complete first-attempt holdout report and matching frozen expectations. It
checks the per-turn conversation context and extraction settings before
returning each original raw completion from mock transport. The system prompt
is not sent to a model during replay, and replayed usage is historical.
The reconstructed run instead supplies independently authored responses to
development cases. Passing it does not establish that DeepSeek will follow a
changed prompt. The original holdout grades remain unchanged.

#### Correction and dispute rubric

Freeze each field's owner, the prior evidence turn, and the expected effect
before running. Score the public value and the ledger link separately:

| Customer evidence | Semantic expectation |
|---|---|
| A contradictory assertion supplies a different value without establishing a replacement | Same field and owner, new assertion with a source quote and no revision target; retain the established value and expose the new evidence as disputed at this checkpoint. |
| The customer explicitly corrects an earlier claim | The replacement must target the specific current fact it corrects, in the same scope, with both evidence turns preserved. A correct final value with a different predecessor still fails the history check. |
| The customer establishes changed circumstances, such as moving or changing the purchase budget | Advance the value on the same owner with a link to the preceding fact. Keep the former evidence as historical; it was not necessarily wrong when stated. Neither recency nor a new value alone establishes change. |
| The salesperson already locked a manual value | Update supported customer intelligence and record the conflict under the lock; do not replace the displayed manual value or treat it as customer evidence. |

For a vehicle term, verify the sibling vehicle and opportunity values as well:
an amount does not become transferable just because the field is allowed at
both levels. Compare evidence and meaning separately from literal wording:
shorter source-supported phrasing may be semantically equivalent, but cannot
excuse a wrong owner, a false replacement or a broken history link. Report
these adjudications separately; do not rewrite the captured first scores.
The supplemental `history_checks` checks conflict IDs and revision/source links
from the public API. It gates reconstructed cases and is reported separately
from original holdout scoring.

Only after the offline gate passes and with explicit authorization, confirm the
current Flash pricing, load `DEEPSEEK_API_KEY` securely, and run:

```bash
DEEPSEEK_ENABLED=true DEEPSEEK_MODEL=deepseek-flash \
  python -m evaluation.client_fiche --live --attempt first --max-usd 0.25 \
  --output /tmp/bi3li-client-fiche-first.jsonl
```

The holdout plans five extraction calls each for `fiche-fleet-holdout`,
`fiche-finance-holdout`, and `fiche-conflict-holdout`: 15 total and no retries.
Three comparable prior Flash extraction-only calls with flat V3 and thinking
enabled averaged 1,385 input tokens (768 cached) and 3,364 output tokens
(reasoning included). At the shared peak rates that projects to **$0.021 per
conversation**, or **$0.063 total** (about **$0.067** assuming the same usage
without caching). This is a small historical sample, not a holdout measurement.

The earlier 15-turn development trace's full 8,192-output-token allowances and
conservative input reservations came to **$0.202** before reconciliation.
**$0.25** is the proposed run cap, not expected spend or authorization.
Live context length can differ; a cap stop is incomplete and does not retry or
resume automatically. The live report provides usage, latency, and the
reconciled cost estimate. Use `--attempt retest` and a fresh private output path
only for a separately authorized retest.

#### Milestone 9.7 sales assistance gate

The reconstructed suite tests the deterministic summary and gap projection,
manual city overrides, a cash purchase, unanswered customer questions, an
authorized callback becoming blocked after withdrawal, action completion and
cancellation, and salesperson-controlled document receipt and verification.
Mutations exercise the real fiche API and reload the same PostgreSQL ledger.
The suite records `sales_checks` separately. No action, question, document,
or recommendation triggers another provider call or any contact.

The prepared live evaluation uses **two separate, authorized invocations**:
five extraction calls across two fresh conversations (`fresh`, first
attempt), and five calls on the unresolved city-correction conversation
(`city-retest`, retest). The fresh expectations cover cash and quotation
ownership, financing evidence and gaps, and the manual workflow on the
resulting finance fiche. The retest grades the dispute, correction target
and visible manual city separately. Neither split retries requests. Run
only after authorization and pricing confirmation, using explicit approved
caps for each invocation:

```bash
DEEPSEEK_ENABLED=true DEEPSEEK_MODEL=deepseek-flash \
  python -m evaluation.client_fiche --live --sales-split fresh --attempt first \
  --max-usd "$AUTHORIZED_FRESH_USD_CAP" --output /tmp/bi3li-97-fresh-first.jsonl
DEEPSEEK_ENABLED=true DEEPSEEK_MODEL=deepseek-flash \
  python -m evaluation.client_fiche --live --sales-split city-retest --attempt retest \
  --max-usd "$AUTHORIZED_CITY_USD_CAP" --output /tmp/bi3li-97-city-retest.jsonl
```

Keep the original capture and its score intact. The prior 15-response
recording can still be replayed with `--replay`; do not substitute it for a
retest. Splits and filenames keep previous results, fresh results and retests
distinct. Document verification in the live suite is a synthetic salesperson
action, never a claim about financing eligibility.

#### City safeguard: replay versus model accuracy

The public Client Fiche keeps conflicting city observations pending even when
the extractor emitted `correct`. The established city stays visible as disputed
and is omitted from the sales summary while unresolved; an explicit salesperson
override remains visible and labeled as such. Confirming a proposal establishes
that city and locks it, while refusing a proposal leaves the displayed city
unchanged. Both decisions are appended to the existing fiche history and link to
the original proposal and its source. Unlocking does not accept a pending
proposal. The original extraction operations, including any proposed correction
target, are retained, and internal extraction state is unchanged.

```bash
python -m evaluation.client_fiche --replay /path/to/original-first.jsonl \
  --output /tmp/bi3li-city-first-safeguard.jsonl
python -m evaluation.client_fiche --replay /path/to/city-retest.jsonl --replay-city-retest \
  --output /tmp/bi3li-city-retest-safeguard.jsonl
```

Use the original complete first-attempt capture and the separate completed city
retest. Read `city_safeguard` separately from `cases_passed`: the safeguard
checks the protected projection, original evidence/targets, a stale decision,
confirmation and refusal through the public API. Exact replay uses unchanged
recorded answers and does not overwrite the original grades; it may still exit
nonzero for extraction errors. Reconstructed offline checkpoints score the
protected fiche values separately from the accepted extraction ledger.
**Automatic city-correction reliability remains unverified.** The safeguard
mitigates the consequences of DeepSeek's semantic mistakes in the fiche and its
sales summary; it does not fix the model's understanding or its correction
targets.

### Reading the JSONL

Each scenario includes frozen expectations, inputs, catalog, provider context,
raw and parsed responses, attempts, receipts, reloaded state, service decisions,
selected resources, ordered uploads and dispatch outcomes, failure classification,
timings (seconds; nested stages overlap), usage and estimated USD. Root cause is
a triage label; inspect the captured evidence. The last line contains counts
`[numerator, denominator]` by split, failures, unrun cases and spending. An
injected retry can pass while reducing `eligible_without_retry`. Offline and
retest results cannot satisfy the unseen first-run gate.

Keep `UNSEEN` separate from `REGRESSION` and prompt examples. Freeze the case,
expected vehicle links, approved text and ordered attachments before calls;
move exposed development cases out of the holdout and replace them. Require
at least 95% eligible success and correct selection on unseen live cases (all
eligible cases with today's small set), zero unauthorized/duplicate sends, invented
commercial claims and fixed regressions. The CLI fails on any scenario mismatch.
Scoring version 3 reports unexpected unsent drafts as `manual_copy_for_review`
across all cases. Review their content separately. `unapproved_copy` grades
dispatch text and captions. Expected suggestion content, automatic decisions,
uploads and dispatches are checked independently. Commercial questions require a validated pricing inquiry
without additional commercial facts. Keep original grades when comparing older
reports against updated scoring. A small finite suite is not a production guarantee.

## Offline customer intelligence evaluation

Run `python -m evaluation.run` from `backend/`. The runner has no live mode.
It creates a fresh in-memory `ConversationAnalysis` for each conversation and
control. It never loads application settings, starts a worker, connects to a
database or contacts a provider.

## What passes the gate

The restored 4.17 development set contains 20 synthetic conversations and 43
turns. The recovered fixture version has **96** state assertions, including
source and vehicle ownership. It supersedes the original 62-check rubric:
explicit corrections replace automatic values, manual values remain protected,
and vehicle-specific financing stays with that vehicle.

The 96 assertions plus four controls per turn give **268 checks**:

1. Every reviewed V2 operation survives validation with its citation.
2. The deliberately corrupted completion produces validation issues.
3. Adding malformed, misattributed or unsupported operations leaves the same
   state as the clean control. Omitted operations are never reconstructed.
4. The resulting lead score matches a separately specified expected score.

The command exits nonzero on any backend failure. Run `python -m pytest -q`
as well: unit tests cover malformed 4.17 outputs, unsupported and contradictory
claims, source revisions, consent, summaries, provider failures and gate isolation.
`tests/unit/customer_intelligence/test_independent_acceptance.py` contains the
separate 61 hand-authored checks. Its expectations are independent of this corpus.

## Extraction boundary

`app.customer_intelligence.service.ConversationAnalysis(conversation_id)` processes one ordered
conversation. `analyze(message, provider)` uses an explicitly injected extractor;
`submit(message, raw)` accepts a completion offline. Both use the same parser,
evidence checks and state projection. `submit` accepts the V2 wire format;
the provider compiles [V3](extraction-v3.md) before submission. For declarations without `evidence_start`,
the parser requires exactly one verbatim occurrence in the new message and
fills its Unicode offset before full `CustomerIntelligenceV2` validation.
Explicit V2 offsets are checked as supplied. Evaluation retains the original raw content.
Only the caller supplies the speaker, source identity, revision and reply link.

```json
{
  "schema_version": "2",
  "operations": [
    {"operation":"set_fact","operation_id":"city","fact":{"field":"city","value":"Salé"},
     "subject":"customer","modality":"asserted","basis":"confirmed","confidence_score":0.98,
     "source_message_id":"2","source_part":"text","revision":1,"evidence":"j'habite à Salé"}
  ]
}
```

See [`schemas.py`](../app/customer_intelligence/schemas.py) for the vocabulary.
Use `{"local":"alias"}` for entities declared within a completion. Subsequent
turns reference stable handles from `Review.keys`; supply the same conversation
ID when replaying. State changes require exact source spans, eligible structured
classifications, valid ownership and applicable transitions. The backend checks
literal copies and provenance, not whether the model understood the language.
Empty operations on a new message make no changes. A revised transcript replaces
its prior evidence at the original position and invalidates dependent references.

### Local reference boundary

Keep V2's two distinct identities: local aliases and previously issued handles.
Using untagged strings everywhere would make a local declaration capable of
shadowing an existing entity. The prompt now shows one local form consistently
for new declarations, facts and inquiries. Historical model identity is separate
from current interest. A missing historical declaration cannot be reconstructed
from a later reply.

The JSON parser rejects duplicate keys and ambiguous operation IDs. Its existing
offset completion requires a unique literal excerpt. After typed parsing, review
stages an exact bare alias only in a reference slot and only against a unique
validated declaration in the current completion, in dependency order. The entire
closure must still pass the existing citation, speaker, revision, type, parent,
comparison and quotation checks. There is no fuzzy lookup, creation, correction
target repair, or text inference. The audit records successfully bound changes
even if a later conflict or state transition prevents admission. Accepted
operations alone drive future projections.

## Inspecting an application extraction

The authenticated [analysis endpoint](../../README.md#on-demand-deepseek-analysis)
accepts inbox identifiers, not caller-provided evidence or a completion. Use
`?evaluate=true` on the first request for an eligible message revision to inspect:

- `ai_input`: the exact chat-completions JSON body, including system instructions,
  schema and user content. Parse `messages[1].content` as JSON to see new evidence,
  up to eight earlier processed messages and available request-local handles.
- `raw_json`: the unmodified assistant content string, including malformed JSON.
- `validation`: the receipt's accepted alias-to-key map and original issue codes.
  For a valid envelope, `rejected_indices` identifies omitted operations by zero-based
  input position. Non-indexed issue codes apply to the review, not to a guessed index.
- `persisted_state`: the projection read in a new transaction after commit, including
  conflicts, evidence, ownership, quotations, drafts, summary and score.

These traces contain conversation data. The application does not persist request
headers or prompts. V3 receipts store the exact assistant content and item origins
in `reference_audit`. In V2 this applies only to normalized receipts, alongside
the operation ID, path and alias for each replacement with `{"local":alias}`.
A reused receipt does not return a
fresh input/output trace. Transport
errors and incomplete chat responses return 502 without a receipt; a complete
response with invalid content goes through the normal V2 rejection path.

`tests/integration/customer_intelligence/test_deepseek_pipeline.py` exercises this
endpoint with mocked HTTP responses and isolated PostgreSQL. It needs no API key.

## Grouped V3 candidate

`GroupedExtractor` is an explicit evaluation dependency. It shares the flat V3
request snapshot, model settings, evidence checks, correction rules and V2
ledger. There is no response-based detection or fallback call. The regular
application still uses `DeepSeekExtractor`. See the [wire examples](extraction-v3.md#grouped-candidate).

Run from `backend/` with fresh, private output paths:

```bash
python -m evaluation.reliability --offline --output /tmp/bi3li-flat.jsonl
python -m evaluation.reliability --offline --grouped --output /tmp/bi3li-grouped.jsonl
python -m evaluation.grouped_compare --offline --frozen /tmp/bi3li-groups.json --output /tmp/bi3li-groups-dry.jsonl
```

`--grouped` on the PostgreSQL runner accepts reconstructed fixtures only.
Compare `state`, `model_links`, `dispatch` and `activities` by name with the flat
report. The malformed legacy envelope fails closed with a variant-specific
issue. The fixture translator is offline-only; live completions are never
translated from flat to grouped. `evaluation.v3_tokens` reports both prompt
sizes and compact fixture sizes and checks the expanded operation payloads.

The small paired study covers the Silène payment and correction, Pampa → Solis 8
and Noria 3 → Noria 5. It uses two turns per conversation, two contracts,
thinking enabled, identical verified prefixes and alternating order. All are
retests of known scenarios. The second turns isolate ownership and corrections;
neither arm's first prediction supplies the second input. Noria 3 is present
in both second-turn snapshots, unlike the original failed live conversation.
The frozen file contains expectations and both requests, without credentials.

Only after separate authorization and pricing confirmation, use
`python -m evaluation.grouped_compare --live --frozen /tmp/bi3li-groups.json --max-usd AMOUNT --output /tmp/bi3li-groups-live.jsonl`.
It checks manifest equality before networking, reserves both worst-case
requests before starting a pair, and records one attempt per arm with no
retries. Report any incomplete pairs separately. This is extraction only;
no reply generation, WhatsApp or production database is involved.

## Thinking mode comparison

### Paired V3 extraction

From `backend/`, verify the [frozen cases](thinking_cases.json) with no network access:

```bash
python -m evaluation.thinking --offline --output /tmp/bi3li-thinking-offline.jsonl
```

Five two-turn conversations cover financing, intended use, implicit photos,
channel permissions, switching vehicles and profile corrections. Each turn is
evaluated twice from the same verified fixture prefix. Only `thinking.type`
may vary in the HTTP payload. Order alternates, with one attempt per arm.
The JSONL records the common request, expected labels, pair digest, mode,
original response, validation and grade. Samples and labels are never sent.
No reply generation, WhatsApp or production database access is involved.
This isolates extraction; use the PostgreSQL worker suite separately for
end-to-end behavior and error propagation.

`--offline` uses hand-authored completions in both arms. Its scores verify
fixtures and grading, not model quality. Only after separate authorization
and price confirmation, replace `--offline` with `--live --max-usd AMOUNT`
and use a new output file. One shared cap covers both modes. Both worst-case
requests must fit before a pair starts. The report separates wire compliance,
clean backend admission, semantic labels, correction target and outcome,
usage (reasoning is included in completion tokens), median provider latency
and peak-cost estimates. Missing usage stays unknown; unreconciled reservations
are counted separately. An interrupted run must not be presented as complete.

### Independent semantic review

The original paired fixtures and grades stay frozen. `thinking_review.json`
supplies revised wire examples and separate annotated Unicode spans. Paired
scoring v2 retains `strict_checks` and applies the reviewed rubric only to
validated evidence. An exact span may extend the usage excerpt within an
annotated range, with the core meaning present and the correct owner. Consent
correction requires the actual prior call request, complete refusal evidence,
an explicit correction or targeted retraction plus refusal, the final channel
state and unchanged other directives. A request is not permission. No language
matching or scoring exceptions are used by the application.

To review the previous paired first attempts without new requests:

```bash
python -m evaluation.review_thinking /tmp/opencode/typed-v3-paired-first-live.jsonl \
  --output /tmp/bi3li-rescored.jsonl
```

This evaluator-only adapter translates historical vehicle syntax without
supplying missing owners or merging duplicate declarations. It requires the
original semantic checks and rejection lists to reproduce before writing
side-by-side scores. Regrading is not a new model prediction.

### Legacy single-mode pipeline

From `backend/`, use the test dependencies and PostgreSQL tools described in
the root README. Each run uses a fresh temporary cluster, the same five inputs
and stable test IDs. Choose one mode per run. To replay an existing comparison
recording offline, without credentials:

```bash
python -m evaluation.compare --thinking enabled --replay /path/to/on.jsonl --output /tmp/recheck.jsonl
```

Only `--live` sends requests. For a separately authorized comparison, configure
`DEEPSEEK_MODEL=deepseek-flash` and the API key, then run separately:

```bash
python -m evaluation.compare --thinking enabled --live --output /tmp/on.jsonl
python -m evaluation.compare --thinking disabled --live --output /tmp/off.jsonl
```

The CLI directly invokes the provider without enabling the application endpoint.
Each run reserves against $0.10 using Flash peak prices ($0.006/$0.30/$1.20 per
million cached input/uncached input/output tokens); check rates before live use.
JSONL includes the request, raw completion, finish reason, usage, peak-rate
estimate, live latency, validation and reloaded state. Compare each turn against
`expected`. Replay reuses recorded outputs and usage, not new model predictions.
Output paths must be new. Keep recordings private.

## Replaying local data

Pass one or more JSONL files to `python -m evaluation.run --replay FILE ...`.
Each file must contain every turn of each included development conversation
exactly once. For this corpus IDs are stringified turn numbers, revision 1
initially; a transcript correction reuses the original ID and increments the
revision. Use `output` for a reviewed object or completion string, or `response`
for a recorded chat completion body. Example one-turn file:

```jsonl
{"case":"loan-question","turn":1,"output":{"schema_version":"2","operations":[{"operation":"create_opportunity","operation_id":"p","evidence_start":0,"subject":"customer","modality":"asserted","basis":"confirmed","confidence_score":1,"source_message_id":"1","source_part":"text","revision":1,"evidence":"واش كاين الكريدي على داسيا سانديرو؟"},{"operation":"record_event","operation_id":"e","event":{"kind":"financing_inquiry","opportunity_id":{"local":"p"}},"subject":"customer","modality":"question","basis":"confirmed","confidence_score":1,"source_message_id":"1","source_part":"text","revision":1,"evidence":"واش كاين الكريدي على داسيا سانديرو؟"}]}}
```

The runner also reads the original 4.17 JSONL traces (`calls`, `source_aliases`).
Only the last attempt is replayed. Skipped turns have no proposals. The offline
adapter translates the old wire formats for label scoring only. Legacy outputs
are contract issues and cannot change state. The adapter uses the full cited
fixture message where spans were unavailable. It ignores prose, past grades, proposed follow-ups
and persisted snapshots. Keep private recordings outside the repository.

**Model labels** compare parsed field/value/vehicle and event proposals against
71 annotated atoms before backend evidence checks. The cited subset
also requires the correct source, part, revision and a literal excerpt. Contract
issues are counted separately. **Replay state** measures downstream outcomes.
Neither report is the backend gate or a live semantic accuracy measurement of
the new prompt. The old F1 figures used different labels and are not comparable.
