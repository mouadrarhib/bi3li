# Bi3Li — Permanent AI Reliability Testing Framework

## Instructions for Codex

Read and strictly follow `AGENTS.md`.

Implement a reusable end-to-end AI reliability evaluation framework for Bi3Li. The objective is to validate DeepSeek and the backend as one complete system, not merely to pass unit tests with ideal mocked responses.

### 1. Live end-to-end evaluation

The primary AI validation mode must use real DeepSeek API responses and the same application execution paths used in production:

- Incoming customer messages and completed voice transcripts in Arabic Darija, Arabizi and French.
- Customer intelligence extraction, evidence validation and PostgreSQL persistence.
- Conversation memory, implicit references, vehicle selection and vehicle corrections.
- Dynamic account-specific vehicle catalogs and resource libraries.
- Manual reply suggestions, background preparation and automatic sending decisions.
- Backend eligibility checks, actual resource retrieval and simulated WhatsApp dispatch.

Exercise the actual worker and sending pipeline, including multi-item photo sending. Do not substitute an isolated validator for the complete workflow. Distinguish completed-transcript tests from actual speech recognition tests; where audio is available, test the existing transcription pipeline separately as well.

### 2. Realistic evaluation dataset

Create reusable multi-turn scenarios with frozen expected outcomes before running live calls. Include different catalog sizes, arbitrary vehicle names, multilingual references, rapid incoming messages, changing vehicle selections, archived resources, missing files, and different user accounts.

Preserve previously confirmed failures as regression cases, including conflicting JSON contracts, implicit photo requests, irrelevant optional evidence citations, exact-name matching failures, stale suggestions and incomplete gallery sending.

Clearly distinguish captured real AI outputs from reconstructed fixtures. Keep unseen evaluation scenarios separate from cases used to improve prompts. Report first-attempt results separately from retests.

### 3. Offline regression mode

Retain a free offline mode that replays recorded DeepSeek responses and tests plausible variations, including missing optional fields, different citations, malformed JSON and conflicting selections. Run these through the full backend pipeline with isolated PostgreSQL and simulated transport.

Verify that valid actions succeed and unsafe or unauthorized actions remain blocked. Cover user isolation, resource approval, consent withdrawal, stale messages, duplicate prevention, emergency stop, partial gallery delivery and uncertain transport outcomes.

### 4. Evaluation runner and cost controls

Reuse the existing evaluation infrastructure and production AI provider, prompts, context builders and worker services. Provide documented commands for offline regression and explicitly enabled live DeepSeek evaluation. Support targeted feature suites and a complete AI regression suite.

Use isolated PostgreSQL databases, synthetic customer data and simulated WhatsApp transport. Never send real WhatsApp messages during automated evaluations.

Provide configurable API spending limits, defaulting to $0.05 per live run. Stop before a call if its conservative estimated cost would exceed the configured limit. Report estimated and actual usage where available, including retries, reasoning tokens and cached input. Live calls require explicit authorization; do not run paid calls automatically in CI or during this implementation.

### 5. Reliability reports

For each scenario, report:

- Customer messages and expected behavior.
- Actual DeepSeek output and structured decisions.
- Validated customer state, catalog IDs and selected resources.
- Backend acceptance or rejection reason.
- Actual simulated dispatch results, including each attachment.
- Root cause classification: AI understanding, contract compliance, context, backend validation, resource retrieval, worker or transport failure.
- End-to-end latency, stage timings, token usage and estimated API cost.

Protect sensitive data in logs and reports. Do not store API keys, real customer messages or private media in regression fixtures. Record enough sanitized evidence to reproduce failures without paying for the same AI calls again.

### 6. Mandatory validation policy in AGENTS.md

Document these distinct statuses: implemented, offline verified, live AI verified and real WhatsApp verified.

Every future feature that affects DeepSeek, customer intelligence, conversation context, catalog resolution, resources or AI-controlled sending must pass relevant offline tests and an explicitly authorized live end-to-end evaluation before being declared AI-validated. Unit-test counts and valid JSON alone are not evidence of end-to-end reliability.

Real WhatsApp verification is a separate, explicitly approved test restricted to the authorized test number. Do not claim real delivery based on simulated transport.

### 7. Acceptance targets

- At least 95% eligible response success and correct resource selection on the relevant unseen live evaluation suite.
- Zero ineligible or unauthorized dispatches, duplicate sends, invented commercial claims or previously fixed regressions in tested scenarios.
- Preserve existing sending safeguards and fail closed on unresolved safety issues.
- Report actual numerators, denominators, limitations and remaining failures. Never imply that passing a finite test suite guarantees production reliability.

### Scope and deliverables

Keep the framework simple. Do not modify application behavior, DeepSeek prompts, business logic or sending safeguards. Do not introduce another AI model or linguistic rules.

Implement the runner, fixtures, reports and AGENTS.md policy. Run offline verification only for this implementation. Provide the exact commands for the first live evaluation, with the spending cap, but do not execute paid calls yet.

No paid API calls, real WhatsApp sends, commits or pushes. Report the implementation, offline test results, limitations and how to run the live suite concisely.
