# DeepSeek extraction V3

[Full JSON Schema](extraction-v3.schema.json) · [Typed definitions](../app/customer_intelligence/v3_schema.py) · [Provider prompt](../app/customer_intelligence/v3_prompt.py)

The schema describes the response, not the context or the database. It is not
sent with the prompt. Configuration selects one protocol before the request.
V3 changes extraction only. A reply recommendation is a separate existing stage.

For new payment, purchase detail and timing observations, `owner_level` can
disambiguate the `on` anchor. A vehicle anchor with `purchase` resolves to its
parent. A `vehicle` level requires an actual vehicle anchor. Corrections inherit
their target's owner. City observations may declare `revision_basis` as
`assertion`, `correction` or `move`. An assertion cannot replace a prior city.
The latter two require a correction target. Earlier responses without these
attributes retain their original interpretation.

Customer-reported supporting documents can carry an optional pair of
`document_type` and `document_status`. The status distinguishes possession,
absence and a plan to obtain the document. The original quote and purchase
scope remain part of the observation. This is customer-reported evidence and
does not set the salesperson's document verification status.

## Automotive completeness examples

Given `v1` = Express and `v2` = Master in the same plan, quantities and uses
retain independent owners. With “2 Express pour livraison et Master pour
transport du personnel” as new evidence:

```json
{"v":3,"items":[
  {"type":"fact","field":"quantity","on":"v1","value":2,"q":"2 Express","by":"customer","mode":"asserted","p":0.97},
  {"type":"fact","field":"intended_usage","on":"v1","value":"livraison","q":"Express pour livraison","by":"customer","mode":"asserted","p":0.97},
  {"type":"fact","field":"intended_usage","on":"v2","value":"transport du personnel","q":"Master pour transport du personnel","by":"customer","mode":"asserted","p":0.97}
]}
```

Master quantity is unknown. `on:"o1"` represents plan-wide evidence only.
An update such as “Finalement 3 Express” uses `"correct":"f2"` in place of
`"on"` if `f2` was issued for the Express quantity. The compiler inherits the
owner from the target. An update does not recompute any stated plan total.

For “Ma banque dit que mon dossier est accepté”, with `o1` the purchase:

```json
{"v":3,"items":[
  {"type":"fact","field":"financing_application_status","on":"o1","value":"approval_reported","q":"Ma banque dit que mon dossier est accepté","by":"customer","mode":"asserted","p":0.97}
]}
```

Bank relationship and activity are conversation-scoped reports. Eligibility
support and progress are cited observations; progress is writeable in the
extraction contract only for its corresponding speaker. `lender_decision`,
`financing_eligibility` and authoritative `sales_stage` are salesperson-only
fiche edits and are outside the extraction contract. Historical V2 stage and
funding observations still replay as customer reports.

## Wire format

Return `{"v":3,"items":[]}` if there is no new supported evidence. Each item
needs exactly one `type` (`opportunity`, `vehicle`, `fact`, `event`,
`clear`, `resolve`, `retract`), a literal excerpt (`model` for a named vehicle,
`q` otherwise), `by` (whose claim),
`mode` and `p` (confidence). `field` and `kind` name the business attribute
or event within a fact or event. They never replace `type`. The earlier pilot
format (`new`, untyped items, `tN`) is not accepted as this wire format. Keep
pilot recordings with their original grades; existing V2 ledger rows need no conversion.
The backend verifies speaker attribution and the existing confidence threshold.
`asserted`, `question` and `planned` specify confirmed evidence of that modality;
`inferred` means an inferred assertion, allowed only for interest or insight.
No default attribution, consent, confidence or modality. Optional fields may be
omitted. All objects reject unknown keys. Duplicate JSON keys invalidate the
envelope. Limit: 64 KiB per wire document, 64 items and 64 expanded operations.

| Reference | Meaning |
| --- | --- |
| `h1`…`h8` | Earlier evidence only. `ctx` expands to exact source parts and revisions. |
| `o1`, `v1`, `q1` | Existing opportunity, conversation vehicle, quotation |
| `c1` | Offered seller catalog entry `[make,model]`, only on model evidence |
| `f1` | Current fact, for correction of the same field or clearing |
| `e1` | Current event, for a compatible correction or resolution |
| `r1` | Other historical operation, retraction only |
| `n1` | First item in this output, only if it explicitly declared a compatible entity |

Numbers start at one. Handles are interpreted using the snapshot for this call.
`on` supplies one anchor. Fixed opportunity fields use its sole opportunity,
vehicle fields require a vehicle, and flexible fields retain the selected scope.
Profile facts and contact directives have no `on`. An existing quote supplies
its owner. `quote:"new"` explicitly opens a quotation; later references can
use the request's item number. A comparison requires distinct vehicles under
one opportunity. Corrections use `correct` instead of `on`; the prior operation
supplies scope. An event correction must preserve contact channel, action and
quotation identity; related inquiry, timeline, funding or appointment changes
still require valid V2 transitions. `type:"clear"` requires `target:"fN"`;
`type:"resolve"` requires `target:"eN"` and `resolution`. Use `type:"retract"`
with an issued prior target for erroneous evidence only. A missing, mismatched
or stale correction never becomes a new claim. A fresh explicit customer
decision is distinct from a correction.

For facts, a different value by itself is a new assertion, not evidence that
the previous claim should be replaced. Submit it for the same owner without
`correct`; the ledger can retain it as disputed. A customer can explicitly
correct a prior claim (it was wrong) or establish that circumstances changed
(it was true earlier). Both use the existing `correct` handle for a clearly
identified current fact of the same field and owner, and retain the older
evidence. Cite what establishes the replacement. If the customer names a
different prior value, do not redirect to whichever handle happens to be
current. Only admit a standalone assertion if the source supports it separately.
The backend checks literal evidence, references and applicability, not the
meaning of natural-language correction cues.

One `type:"vehicle"` item declares the vehicle and, if named, records the model.
The required `model` is its exact literal citation. A longer `q` must occur
verbatim in the current message and contain the exact model. New declarations
anchor the unique mention within the quote; `start` locates the quote itself.
The model fact retains the full quote. Omit `cat` for a named
vehicle outside the catalog. For an unnamed vehicle use `model:null` and an
exact `q`, never a catalog handle. A later identification uses `on:"v1"` on
that unnamed vehicle; correcting a known model uses `correct:"f1"` instead.
The former `type:"model"` and separate `field:"model"` are no longer wire items.
The catalog label is never substituted for the customer text. For repeated
declaration excerpts supply `start` as the zero-based Unicode offset. A
historical mention alone is not a purchase decision.

A single first vehicle without an existing or declared opportunity supplies
its own structural parent with the same evidence and confidence. No existing
owner is guessed. Use `on:"o1"` to add a vehicle to a known opportunity.
Declare a plan explicitly for separate purchase contexts, a shared parent of
multiple vehicles, or to distinguish plan-wide from vehicle-specific terms.
`n1` always denotes the first declared item itself, never its generated parent.
With no prior plans, a vehicle can omit `on` after one local opportunity.
Plan-only and vehicle-only facts can omit `on` when exactly one earlier
declaration provides that required scope. Money and inquiries can belong to
either level, so specify `on`. Unknown handles never trigger implicit binding.

JSON Schema validates shape. Runtime checks additionally enforce exact input
spans, reference membership, type, order, ownership, applicable scope, source
revision, thresholds and transitions. A bad member is quarantined so an independent
opt-out can still be admitted; structural issues block automatic review. An invalid
envelope never falls back to V2. The V2 ledger remains authoritative on reload.
`reference_audit.origins` maps original item positions to generated aliases;
an empty list denotes an uncompiled item. A standalone named vehicle at position 1
produces `n1p`, `n1` and `n1m`. Acceptance is recorded separately. Treat this audit
as private customer data.

## Examples

Customer: “بغيت تصاور ماستر”. The provided catalog identifies `c2` as Renault Master.

```json
{"v":3,"items":[
  {"type":"vehicle","model":"ماستر","cat":"c2","by":"customer","mode":"asserted","p":0.98},
  {"type":"event","kind":"general_inquiry","on":"n1","q":"بغيت تصاور ماستر","by":"customer","mode":"asserted","p":0.97}
]}
```

Customer: “Je compare la Palma et la Dune.” Neither has a confirmed catalog link.

```json
{"v":3,"items":[
  {"type":"opportunity","q":"Je compare la Palma et la Dune.","by":"customer","mode":"asserted","p":0.96},
  {"type":"vehicle","model":"Palma","on":"n1","by":"customer","mode":"asserted","p":0.97},
  {"type":"vehicle","model":"Dune","on":"n1","by":"customer","mode":"asserted","p":0.97},
  {"type":"event","kind":"vehicle_comparison","vehicles":["n2","n3"],"q":"Je compare la Palma et la Dune.","by":"customer","mode":"asserted","p":0.96}
]}
```

Follow-up: “Et son prix ?” History `h1` identifies `v1`. This asserts no price.

```json
{"v":3,"items":[
  {"type":"event","kind":"pricing_request","on":"v1","ctx":["h1"],"q":"Et son prix ?","by":"customer","mode":"question","p":0.96}
]}
```

Customer corrects the down payment at `f1`. Currency evidence is in this message.

```json
{"v":3,"items":[
  {"type":"fact","correct":"f1","field":"down_payment","value":30000,"currency":"MAD","q":"Non, mon apport est de 30 000 MAD","by":"customer","mode":"asserted","p":0.99}
]}
```

Customer compares two existing vehicles and withdraws message permission.

```json
{"v":3,"items":[
  {"type":"event","kind":"vehicle_comparison","vehicles":["v1","v2"],"q":"Je compare les deux modèles","by":"customer","mode":"asserted","p":0.96},
  {"type":"event","kind":"contact_directive","action":"message","allowed":false,"q":"Ne m'envoyez plus de messages","by":"customer","mode":"asserted","p":0.99}
]}
```

## Grouped candidate

This evaluation-only variant uses the same envelope and leaf payloads. The
standalone JSON schema in this directory describes **flat** V3. Grouped wire
validation is in `app/customer_intelligence/v3_grouped.py`. A provider may
never supply an `nN` handle. Children never supply `on`, `correct` or their
own parent identifier. Each child supplies its own evidence and attribution.

Silène: the payment belongs to the plan. Moving the payment inside the
vehicle's `items` would instead assert vehicle-specific financing.

```json
{"v":3,"items":[
  {"type":"opportunity","q":"Pour la Silène je prévois un apport de 25 000 MAD.","by":"customer","mode":"asserted","p":0.96,"items":[
    {"type":"vehicle","model":"Silène","cat":"c1","by":"customer","mode":"asserted","p":0.97},
    {"type":"fact","field":"down_payment","value":25000,"currency":"MAD","q":"un apport de 25 000 MAD","by":"customer","mode":"asserted","p":0.96}
  ]}
]}
```

Switch from Pampa to Solis 8 on a previously issued opportunity. The inquiry
is bound to the new vehicle. No rejection of Pampa is inferred.

```json
{"v":3,"items":[
  {"type":"vehicle","on":"o1","model":"Solis 8","cat":"c2","by":"customer","mode":"asserted","p":0.97,"items":[
    {"type":"event","kind":"general_inquiry","q":"Sift li ghir tsawer Solis 8.","by":"customer","mode":"asserted","p":0.98}
  ]}
]}
```

- One first vehicle can stand alone. Use explicit opportunity groups for
  multiple new vehicles or separate plans. An unnamed vehicle uses `model:null`
  with `q`. Use prior `vN` to name it later, or `correct:fN` to correct a model.
- A comparison lists exactly 2–8 participants in `vehicles`. Use existing `vN`
  handles or inline vehicle declarations. With inline vehicles, put the event
  under a new opportunity or specify `on:"o1"` at the root. Existing members
  must have the same opportunity. Do not repeat inline vehicles as siblings.
- A new `quotation_request` uses `quote:"new"`; its same-message outcomes go
  in its `items` without `quote`. Existing quotations still use `quote:"q1"`.
  The normal speaker, chronology and current-state checks apply.
- Profile facts, consent and revisions remain root items. Invalid branches
  create validation issues and block automatic review. Audit `paths` maps
  each internal item index to the original JSON pointer, aligned with `origins`.

## Offline token measurement

The 38 reference conversations include 55 extraction calls. Input counts include
system and user content separately. Output comparison uses only the 48 clean
V2 extractions (147 operations), excluding seven invalid ones rather than
repairing them. The reconstruction keeps explicit opportunities, combines local
vehicle and model evidence and verifies equal expanded operation counts.
No model generated these V3 samples.

| Content | V2 tokens | V3 tokens | Reduction |
| --- | ---: | ---: | ---: |
| Input, 55 requests | 99,170 | 62,993 | 36.5% |
| Compact JSON, 48 outputs | 17,487 | 4,917 | 71.9% |
| Original V2 whitespace vs compact V3 | 19,447 | 4,917 | 74.7% |

Against these same flat V3 samples, grouped input is 65,963 tokens (+4.7%)
and grouped compact output is 4,763 tokens (−3.1%). The measurement checks
expanded operation payloads for equality, ignoring generated operation names
and ordering. These figures do not predict reasoning tokens or cost.

No chat framing, hidden reasoning, reply generation or cache adjustments.
These are local tokenizer counts, not billed usage or live quality measurements.
From `backend/`, with optional `tokenizers==1.0.1` and a local copy of
[`deepseek-ai/DeepSeek-V4-Flash/tokenizer.json`](https://huggingface.co/deepseek-ai/DeepSeek-V4-Flash/blob/main/tokenizer.json)
(SHA-256 `8f9f37ca37fdc4f5fd36d5cf4d3b0e8392edb4e894fd10cc0d70b4957c8633cf`):

```bash
python -m evaluation.v3_tokens /tmp/opencode/v4-flash-tokenizer.json \
  /tmp/opencode/reference-fresh-15.jsonl /tmp/opencode/reference-existing-23.jsonl
```

The tokenizer is an offline measurement tool only. Regenerate the schema with:

```bash
python -c 'import json; from app.customer_intelligence.v3_schema import Extraction; print(json.dumps(Extraction.model_json_schema(),ensure_ascii=False,indent=2))' > evaluation/extraction-v3.schema.json
```
