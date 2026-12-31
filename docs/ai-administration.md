# Private AI administration

Milestone 12.6 uses the existing platform administrator role. Ordinary
salespeople should be provisioned with `python -m app.cli create-salesperson`;
reserve `create-admin` for the platform operator. Both accounts enroll in the
existing MFA flow. Review the intended holders of the administrator role before
enabling AI: existing roles are preserved. Neither role can read another
account's conversations, attachments, Client Fiche, or resource library.

The private **Administration** section contains AI usage, pricing and budgets.
It links to the existing **Operations and recovery** screen. Read access
requires a valid administrator session. Editing a budget, pause or price also
requires recent authenticator verification and the trusted browser origin.
Salespeople get only an availability boolean and the message
“L’assistance IA est temporairement indisponible.” Their manual tools and
local voice transcription do not depend on this policy.

## Configure and enable

1. Apply migration `6a5d173cb404` on the intended database. It starts with AI
   off, no budgets and no active price. Existing queued jobs become stale.
2. Configure the existing DeepSeek model and API key in the backend's private
   environment. The key is never entered in Administration or sent to the
   browser. Keep `DEEPSEEK_ENABLED=false` until an operator explicitly
   enables provider processing in that environment.
3. In Administration, publish verified rates for the configured model in USD
   per million tokens. Every published version is immutable and only applies
   to new requests. Check the provider's current rates before publishing;
   there is no preloaded price or assumption that historical prices still apply.
4. Enter platform daily and monthly limits, then allow processing. Both limits
   are required. A zero limit allows no provider spend. Per-account daily
   and monthly limits are optional additional caps; a blank value leaves the
   platform cap in force. Pause an account independently when needed.

The administrator sees UTC daily and monthly usage, per-account and feature
estimates, provider outcomes and latency. Alerts at 70%, 90% and 100% use
budget-booked cost, including outstanding reservations and estimated cost.
There is no external alert delivery. Lowering a cap below already booked
cost blocks new reservations; it does not change the ledger.

## Accounting and recovery

- The PostgreSQL gate serializes admission, settlement and policy changes.
  The transaction commits before provider I/O, so a crash cannot erase an
  admitted attempt. Manual, background, and authorized evaluation calls use
  the same platform limits. An authorized paid evaluation also retains its
  separate run cap and needs `DEEPSEEK_EVALUATION_OWNER_ID` set to an active
  platform administrator in the configured billing database. Offline replay
  does not contact the provider or book production spend.
- Before each HTTP attempt, the reserve covers the serialized request plus a
  2,048-token margin at the uncached rate, and the full configured output
  allowance. Monetary arithmetic uses integer nanodollars. Requests are
  assigned to the UTC periods in which they were reserved. Reported tokens
  are stored separately; cache and output rates determine an **estimate**,
  not an invoice. Missing or inconsistent usage retains the reserve and
  displays an unknown cost. If provider usage exceeds an estimate's upper
  bound, the estimate is recorded and further AI processing is paused.
  Compare these estimates to the provider statement before resuming.
- Restarting does not free a reservation. Unsettled attempts older than 15
  minutes appear as interrupted; their original budget period remains
  charged. Only transient HTTP failures and transport errors get automatic
  retries, up to the existing three worker attempts, with a fresh reserve
  for each provider call. A budget rejection or pause does not schedule a
  future paid retry. Background jobs older than five minutes, queued before
  a pause/resume, or left over from an earlier UTC day cannot trigger spend.
  Manual action can still request fresh analysis for a valid conversation.
- The ledger holds no prompts, responses, message IDs, contact data, or
  credentials. Extraction reuses existing owner-scoped receipts for the
  same input, including across workers. Existing automatic-send safeguards
  remain in force. A pause blocks new attempts; requests already submitted
  to DeepSeek may still finish and be billed.
- A point-in-time restore disables the platform gate. Compare restored
  records against provider activity after the recovery cutoff before
  authorizing AI again; a database restore cannot recover unarchived spend.

## Verification

Offline verification: 1,258 backend unit tests, 58 targeted isolated PostgreSQL
tests, 21 frontend unit tests and six browser checks passed. The responsive
checks cover 360, 390, 430, 768 and 1440 pixels. The offline reliability suite
passed 45/45 reconstructed scenarios, including 26/26 eligible simulated
responses and correct resource selections, with zero unauthorized or duplicate
dispatches. These checks do not verify provider billing accuracy, live DeepSeek
reliability or WhatsApp delivery.
