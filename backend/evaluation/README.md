# Offline customer intelligence evaluation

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
evidence checks and state projection. Only V2 is accepted. The DeepSeek adapter
requests a compact V2 JSON format. For declarations without `evidence_start`,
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

## Inspecting an application extraction

The authenticated [analysis endpoint](../../README.md#on-demand-deepseek-v2-analysis)
accepts inbox identifiers, not caller-provided evidence or a completion. Use
`?evaluate=true` on the first request for an eligible message revision to inspect:

- `ai_input`: the exact chat-completions JSON body, including system instructions,
  schema and user content. Parse `messages[1].content` as JSON to see new evidence,
  up to eight earlier processed messages and available stable handles.
- `raw_json`: the unmodified assistant content string, including malformed JSON.
- `validation`: the receipt's accepted alias-to-key map and original issue codes.
  For a valid envelope, `rejected_indices` identifies omitted operations by zero-based
  input position. Non-indexed issue codes apply to the review, not to a guessed index.
- `persisted_state`: the projection read in a new transaction after commit, including
  conflicts, evidence, ownership, quotations, drafts, summary and score.

These traces contain conversation data. The application never stores the AI request
or raw completion. A reused receipt has no original input/output trace. Transport
errors and incomplete chat responses return 502 without a receipt; a complete
response with invalid content goes through the normal V2 rejection path.

`tests/integration/customer_intelligence/test_deepseek_pipeline.py` exercises this
endpoint with mocked HTTP responses and isolated PostgreSQL. It needs no API key.

## Thinking mode comparison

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
