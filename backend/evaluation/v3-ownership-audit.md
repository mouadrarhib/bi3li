# V3 pre-Milestone 9 audit — 2026-12-30

**Decision: flat V3 with thinking enabled is the frozen working contract.
Grouped V3 remains experimental. Neither has passed live reliability
validation.** This report adds an interpretation of existing evidence. It changes
no grade, expectation, response, prompt, validation rule or dispatch decision.

## Architecture and sales rules

The production client selects flat V3 before extraction. Its single `type`
discriminator and snapshot-bound handles keep the provider separate from
the internal V2 evidence validator and PostgreSQL ledger. Local `nN` handles
are limited to earlier declarations in one response. Existing `oN`, `vN`,
`fN`, `eN` and quotation handles must come from the supplied snapshot. Never
repair an unknown handle by guessing an owner. Corrections inherit the
current target's subject and scope. Keep independently valid evidence such
as withdrawals when another item fails, and fail closed on unresolved
structural issues. Raw receipts are private audit material, not a second
source of truth. The [grouped candidate](extraction-v3.md#grouped-candidate)
uses the same downstream checks and is available through offline fixtures
or a separately authorized evaluation only.

| Sales situation | What the validated record should express |
|---|---|
| Customer states a contribution available for any option | Record once on the purchasing opportunity. |
| Contribution or monthly amount tied to a particular model | Preserve the vehicle owner. Never transfer it just because the customer switches. |
| Financing, term, price or stock question | Record the inquiry. Do not infer an agreed term, funds, payment, approval, price or availability. Personalized financing requires human review. |
| Prior interest, alternative or switch | Retain history. Target the new inquiry to its vehicle; require evidence for a separate purchase or rejection of a vehicle or the whole plan. |
| Comparison or quotation | Bind only the compared vehicles in the same purchase; preserve quotation identity and owner across outcomes. |
| Callback, permission or withdrawal | Keep the requested action distinct from permission. Preserve unaffected channels and honor explicit opt-outs. |
| Ambiguous ownership, conflicting evidence or unsupported claim | Do not invent a value or owner. Keep automatic actions subject to existing evidence, recipient, approval and duplicate checks. |

## Method and original scores

The last study is six matched, previously seen extraction turns, not six
independent conversations. The second turns used verified fixture prefixes,
not the preceding predictions. All 12 raw responses were replayed in memory
against their own frozen requests. The manifest, arm order, user contexts,
strict checks, schema decisions, issue lists and rejected indices matched.
No new model call, database write or dispatch was required.

| Frozen measure | Flat | Grouped |
|---|---:|---:|
| Semantic checks on admitted state | 4/6 | 5/6 |
| Schema compliant | 6/6 | 5/6 |
| No validation issues | 6/6 | 5/6 |
| Semantic and clean | 4/6 | 4/6 |
| Payment correction from supplied prefix | 1/1 | 1/1 |
| Switch state / clean switch state | 1/2 / 1/2 | 2/2 / 1/2 |

The previously reported ownership-error counts (flat 2, grouped 1) include
one disputed financing expectation per arm. They are counts against the
frozen rubric, not counts of proven false customer claims. No adjusted
accuracy is assigned here.

## Financing: distinguish customer capacity from a particular offer

“Pour la Silène je prévois un apport de 25 000 MAD.” Both responses stored
exactly `Vehicle: Silène, down payment 25,000 MAD`. The statement supports a
planned contribution for this vehicle. It does not establish available funds
for every alternative, a binding commitment, a deposit already paid or a
credit approval. Vehicle scope is defensible and narrower than plan scope.
There is no evidence here that the amount transfers to another model.

This distinction has commercial consequences. [Renault Maroc's financing
guidance](https://www.renault.ma/finance/financement-easy.html) describes
selecting a vehicle and adapting contribution, term and residual value to
the customer's budget. [Dacia Maroc's offers](https://www.dacia.ma/offres/offres-du-moment.html)
illustrate different contributions tied to vehicle price and offer conditions.
These are examples of sales practice, not a rule prescribing CRM storage.
No dealership-specific requirement mandating plan-wide storage was identified.

Bi3Li already permits both owners (`schemas.py`, `_OpportunityTarget` and
`MoneyFact`). `decisions.py` uses plan terms across options and overlays the
individual vehicle's terms. Its summary distinguishes purchase and vehicle
facts. `reply_suggestions/service.py:needs_human_review` treats a down payment
as sensitive at either scope. Promoting a vehicle amount to the plan could
therefore affect other options even when the immediate summary looks similar.

`thinking.py:check` requires a plan-only payment, and
`grouped_compare.py:run_arm` searches only plan fields for currency. Thus
`down_payment`, `payment_scope` and `currency` all failed from one ownership
assumption. Neither amount nor currency was wrong. A single-car example cannot
test whether funds should follow the buyer to a second vehicle.

Both second-turn recordings used `correct:f1` on a supplied plan payment and
recorded a financing question, not a confirmed 48-month term. In a separate
mechanical check, each actual first-turn projection also issued `f1` for the
payment, but on the vehicle. Applying the same captured correction updated
that vehicle to 32,000 MAD without issues in both arms. This checks target
inheritance only: the model never saw that alternate prefix. It does not
establish live multi-turn success or a requirement for a plan-only inquiry.

## Pampa → Solis 8: three independent findings

Customer: “La, bddelt rayi. Sift li ghir tsawer Solis 8.” The verified prior
state issued `o1` for the purchase and `v1` for Pampa. The customer changed
focus and requested Solis 8 photos. A separate second purchase and a rejection
of the whole purchase are not established. Whether Pampa itself was ruled
out permanently is less certain than the immediate photo request.

1. **Customer information.** Flat V3 attached the inquiry to the right new
   vehicle, but created a second opportunity and asserted
   `no_longer_interested` on the original opportunity. Both passed validation.
   This can suppress the old opportunity's lead score. It is a material
   overstatement, not merely a different internal ID.
2. **Contract.** Grouped V3 emitted `/items/0` as a `vehicle` with `on:v1`
   and `items`, containing a proposed rejection. The handle was real. The
   problem was treating an existing vehicle as a new container. `_Grouping`
   forbids children on `on:vN`; `vehicle` also lacks required `model`, `by`,
   `mode` and `p` in this response. A supported event about an existing vehicle
   belongs at the root with `on:v1`. This describes valid syntax, not a reason
   to assert rejection here. The prompt's nested new-vehicle example may
   explain the pattern; the recording cannot establish the model's reasoning.
3. **Evaluation.** Grouped rejected index 0 (`items[0]:invalid_v3_item`),
   with empty origins for that branch. `/items/1` and its inquiry produced
   three operations: vehicle, model, inquiry. Pampa remained and no rejection
   was admitted. `automatic_review_safe` was false. The frozen semantic pass
   is a statement about surviving state, not a clean output or a successful
   send. Flat's clean receipt also does not prove its state was correct.

The Noria 3 → Noria 5 pair passed both checks in both arms. Its frozen prior
contained Noria 3; the earlier naturally accumulated run had failed to store
it. The paired result does not erase that earlier failure.

## Earlier failure inventory

Categories can overlap. A rejected operation can mean missing information
without a false fact ever being admitted.

| Category | Recorded examples | Assessment |
|---|---|---|
| Incorrect or unsupported customer information | Disabled typed V3 treated “Appelez-moi” as a positive call directive; flat switch recorded a lost purchase | A callback request is not general consent. A model switch is not evidence of abandoning the purchase. |
| Contract/reference failures | Pilot `new` keys and incompatible `t1`; unissued `v1`/`o2`; redundant vehicle/model declarations; grouped wrapper | Keep rejection, audit and independent-sibling handling. Never reinterpret a handle using a later state. |
| Evidence failures | Arabic place or model transliterated into a nonverbatim value; prior V3 rejected longer model quotes | A correct identification can violate literal-copy requirements. Longer verified quotes were recovered in a separate replay; invented or ambiguous spans remain invalid. |
| Evaluation limitations | Delivery-use excerpt boundaries; targeted undo plus separately evidenced refusal; plan-only Silène rule | Review meaning, target, ownership, final permissions and preserved channels independently. Never give credit based only on matching final booleans or a shared substring. |
| Workflow versus extraction | Earlier `two-options` comparison had clean extraction and a manual draft requiring commercial review; pilot stopped on budget | A draft review is not an extraction error or evidence of an unauthorized send. An unfinished case has no success verdict. |

## Decision criteria

Keep the existing contract and both possible financing owners. Do not add
wrapper repair, scope promotion, language heuristics or a permissive
“either owner always passes” rule. Before using a future score as a release
gate, have sales staff independently label fresh cases for transferable
funds, distinct contributions per vehicle, ambiguous scope, corrections after
a switch, vehicle-only refusal and abandoning an entire purchase. Freeze
those labels and prohibited consequences before inference. Check amount,
currency, owner, unsupported additions, omitted facts, structural validity and
automatic-review eligibility separately. Keep historical scores as historical.

For Milestone 9 planning, use validated state with existing review safeguards;
do not rely on these six pairs to authorize automatic handling of personalized
finance or changes to a customer's purchase status.

## Evidence identifiers

Local artifacts in `/tmp/opencode/`; identifiers below are SHA-256 of the
original JSONL bytes. The manifest identifier uses the runner's JSON digest.

| Artifact | Digest |
|---|---|
| `grouped-v3-frozen.json` (manifest) | `92d223ec3260f9decba537d58cb61e3fd6703568022b5f0092a0500c6a5a6f45` |
| `grouped-v3-first-live.jsonl` | `4f3455c6c4cffe47641f26a522eeed0c38c8699c09502595f1609e725e270f9b` |
| `v3-vehicle-target-first.jsonl` | `49f57c1b85048622af193732b1d9ef5b6617a62301f77fb929ec23b6c7f8a8a5` |
| `typed-v3-paired-first-live.jsonl` | `2d1e36d3bcdfe69d1746a915d887233ff926bed77f7afc53d7eccf5fa265314d` |
| `flash-v3-pilot-first.jsonl` | `b0a4e913cd75faf7a88345516f0c5a806a9f394e4e27ff88c4f6fdcc18b27578` |
