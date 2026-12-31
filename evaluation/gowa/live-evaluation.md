# Milestone 12.6.2 — Single-account live evaluation

For the subsequent scoped-access and outage tests, see
[Milestone 12.6.3 — Isolation and recovery](recovery-evaluation.md).

**Status:** The manually paired `eval-a` account is connected and has recovered
from a controlled GoWA restart. The operator's manual text and media were
observed, and the six explicitly approved API sends were accepted, delivered
and read according to GoWA's receipts. The dashboard is
[http://127.0.0.1:30126/](http://127.0.0.1:30126/), and `eval-b` remains unpaired.
This uses the isolated pinned GoWA `v10.11.1` stack with Bi3Li at `12b647d`.

## Verified so far

- The authenticated `eval-a` status returned `is_connected=true` and
  `is_logged_in=true`; the same request without credentials returned `401`.
  PostgreSQL contained one persisted WhatsApp device. The evaluator did not
  inspect paired account credentials, chat contents or identity details.
- Restarted only the GoWA container, keeping PostgreSQL and volumes running.
  The authenticated status showed the **same account reconnected after 4.54 s**
  from the restart command (one trial, probe interval 250 ms, no QR rescan).
  The collector reconnected its authenticated WebSocket and received a real
  `device.connected` event over **both** WebSocket and signed webhook. That
  proves the lifecycle paths for this reconnect; it does not prove message
  delivery or replay.
- The bridge-only receiver passed a signed synthetic webhook diagnostic. It
  verifies both HMAC headers and timestamp freshness. No QR/passkey events
  are requested. For chat events, the collector discards data outside the
  local contact allowlist and omits message bodies, raw payloads and signed
  media links from the trace.

## Connected-account resource measurements

Local cgroup v2 readings, one **47.0-second** quiet phase; **43 samples per
service covering 45.7 s**, with normal health probes, the monitoring socket and
one synthetic webhook diagnostic. CPU is a percentage of one logical core.
RAM is working set. Ethernet bytes are per container (database traffic is
visible from both sides); the disconnected run did not record network bytes.

| Service | Disconnected idle (12.6.1) | Connected quiet (12.6.2) | Connected network RX / TX | Persistent storage, disconnected → connected |
|---|---|---|---:|---:|
| GoWA | CPU 1.76%; RAM median/peak 12.47 / 16.24 MiB | CPU 2.30%; RAM median/peak 34.98 / 106.93 MiB | 39,052 / 76,975 bytes | 1,368 → 1,368 KiB auxiliary storage incl. dashboard; media 0 → 0 KiB |
| PostgreSQL | CPU 9.33%; RAM median/peak 30.62 / 34.82 MiB | CPU 7.70%; RAM median/peak 44.18 / 45.04 MiB | 72,867 / 33,647 bytes | 48,636 → 52,100 KiB, including WAL |

The captured quiet window is a short observation, not a capacity estimate.
The account paired before full instrumentation was armed. Persistent database
growth includes imported history; it does not measure initial-sync throughput
or isolate per-message cost. Reconnect was observed, but full initial-sync,
text and media load windows remain unmeasured; do not re-pair just to obtain a
measurement without agreeing on that test.

## Manual run

The collector is running for this session. It requires Python 3 with
`websockets` (tested on 17.4). Run commands from the repository root:

```sh
# Enter only the explicitly authorized test contact, with country code.
# The prompt does not echo the number.
python3 evaluation/gowa/live_capture.py allow
```

Enter the **other** number that will exchange test messages with `eval-a`.
Use only that chat. If its identity is LID-only, confirm the alias for that
same test contact before adding the known `…@lid`; do not broaden the filter.
Capture files and downloaded-fixture results stay in the Git-ignored,
owner-only `evaluation/gowa/.live/` directory.

1. **Text and receipts.** Mark `text-start`, then manually send five numbered
   messages from the authorized contact to `eval-a` (`m1262-in-01` through
   `m1262-in-05`) and five from the linked primary phone back to the contact
   (`m1262-out-01` through `m1262-out-05`). Space them out so the recipient can
   confirm delivery and open the chat deliberately. Include a quoted reply in
   each direction (use one of the numbered texts as the reply). Enable receipts
   on both test clients and note any withheld receipts or offline device.
   Mark `text-end` after acknowledgments settle. To check messages missed by
   both channels, register each token as `mark expect-m1262-in-01`, etc.,
   or provide the observed phone-send timestamps as described below.
2. **Media.** Mark `media-start`. From the authorized contact send
   `test-image.jpg` as a photo, `test-video.mp4` as a video, and
   `test-document.pdf` as a document, using distinct `m1262-…` captions where
   possible. The files are in `evaluation/gowa/.live/fixtures/`; copy them to
   the sending handset locally. For a real PTT voice note, hold the WhatsApp
   microphone button and read “Bi3Li synthetic voice note, one two six two,”
   or play `test-voice.ogg` into the microphone. Attaching the OGG as a file
   tests ordinary audio, not PTT. Mark `media-end` after the files arrive.
3. **Verify downloads.** `python3 evaluation/gowa/live_capture.py media` lists
   observed test media IDs and metadata; add an ID to fetch that specific item
   via the authenticated device route. Compare the retrieved byte length and
   SHA-256 against provider metadata, plus the original byte hash for the PDF.
   WhatsApp may re-encode normal photos/videos and PTT, so compare those against
   the delivered media hash and check type, dimensions/duration and usability.
   If the hash field is absent, report the limitation. Capture separate disk
   snapshots before media and after download checks using `disk media-start`
   and `disk media-end` so those reads do not skew transfer timing.

Use `python3 evaluation/gowa/live_capture.py mark <label>` for marks and
`python3 evaluation/gowa/live_capture.py report` for the current summary.
To restart only the collector when it is stopped:
`python3 evaluation/gowa/live_capture.py monitor`. It reuses the existing
device webhook destination and refuses to overwrite a different destination.

## Timing and reliability interpretation

- The Linux capture host reported NTP synchronization (Chrony last offset
  approximately 0.6 ms in magnitude). Both collectors use that host's UTC wall
  clock and monotonic clock. For phone-to-host results, capture the actual
  phone tap/open timestamps with a synchronized reference clock; record its
  skew and recording frame period. For each timed text token:
  `python3 evaluation/gowa/live_capture.py mark sent-m1262-in-01 --utc <ISO-8601-time-with-offset>`.
  A terminal mark made by hand is a phase marker, not a precision phone tap.
- First authenticated WS frame arrival and first signed HTTP request arrival
  are independent timestamps. Match by slot, provider message ID and receipt
  type. Report phone-to-webhook and phone-to-WS separately where there is a
  timed send; report signed webhook minus WS arrival as relative transport
  skew, which can be negative. The pinned upstream binary has no
  high-resolution whatsmeow ingress timestamp exposed in its public event
  contract. Its event timestamp is provider time with whole-second precision,
  not local ingress. There is no independent phone-to-GoWA ingress or
  ingress-to-transport segment in this run unless separate in-process
  instrumentation is authorized. These are GoWA's WebSockets, not Bi3Li's.
- Use first observations for latency; repeated receipt and HTTP events are also
  counted. Report sample size, median, nearest-rank p95 and maximum. With five
  observations, p95 equals maximum. Compare ordered tokens against the handset
  ledger, including tokens absent on both channels; inspect receipt IDs and quote
  IDs, duplicate logical events, and gaps following reconnect. With zero manual
  message observations, latency, duplicate-free delivery and ordering are
  **not measured**.

## Media and API compatibility follow-up

The existing `eval-a` session and sole authorized contact are unchanged. The
receiver and WebSocket are running. The instructions below describe the
executed test; use the results below rather than repeating existing sends.

### Manual inbound media

From the same authorized personal number, send these four items to `eval-a`
one at a time. The files are in `evaluation/gowa/.live/fixtures/`. Do not grant
a new contact access or link a second account.

| Item | What to send |
|---|---|
| Voice note | Hold the WhatsApp microphone button and say “Bi3Li synthetic voice note, one two six two.” This checks `ptt=true`; uploading an audio file is a different case. |
| Image | `test-image.jpg` as a photo, caption `m1262-media-image`. |
| Video | `test-video.mp4` as a video, caption `m1262-media-video`. |
| PDF | `test-document.pdf` as a document; use `m1262-media-pdf` as its caption if the phone offers one. |

You can optionally run `python3 evaluation/gowa/live_capture.py mark incoming-media-start`
before the first send and the same command with `incoming-media-end` after the
last upload finishes. Otherwise use the capture timestamps and report the
observation window rather than attributing the entire media upload duration.
For actual phone-to-receiver timing, include the synchronized phone timestamp
and its uncertainty. Dimensions, codec and hash refer to the delivered WhatsApp
copy; photos, video and PTT may be transcoded. For the PDF, compare the hash
against the original fixture as well.

After the operator finishes:

- Correlate webhook/WS events by provider ID, direction and MIME. Record missing
  metadata, PTT state and duplicate events. Keep API fetches outside the manual
  transfer window. `python3 evaluation/gowa/live_capture.py media` lists the
  approved inbound IDs; use `media <ID>` to verify protected download,
  anonymous denial, expected byte length and advertised SHA-256 when available.
  Successful checks save the authorized file in `.live/downloads/` for offline
  validation, without exposing the URL or raw payload. Verify with
  `PYTHONPATH=backend backend/.venv/bin/python evaluation/gowa/check_media.py --mime <actual-mime> <saved-file>`.
  For PTT, also check the 16 kHz mono PCM WAV delivered to the transcription
  provider, optionally running the same local fihrIA preflight on the test note.
- Collect cgroup CPU and working-set RAM from the marked transfer window
  and a separate download validation window. Compare `disk media-preflight`,
  `disk incoming-media-end` and `disk downloaded-media-end`; distinguish
  GoWA media/auxiliary growth from database/WAL allocation. Use the existing
  text and connected-quiet results as reference, not as estimates of media load.

### Outbound API batch — requires separate explicit approval

Proposed scope is **six total messages to the existing authorized contact**:
one text via `/send/message`, three synthetic vehicle photos via three
individual `/send/image` requests, one PTT note via `/send/audio`, and one
PDF via `/send/file`. Each case uses `X-Device-Id: eval-a`, its own idempotency
key and one immediate request, with no automated retry or other recipient.
The three images have distinct captions and are independent deliveries; this
does not test an album or make the sequence atomic. On ambiguous outcomes,
reconcile receipts/history before considering any repeat.

`python3 evaluation/gowa/outbound_probe.py <case>` is a preview. The six
cases are `text`, `vehicle-01`, `vehicle-02`, `vehicle-03`, `voice`, and `pdf`.
The send mode is individually gated, rejects an unconnected slot and records
the attempt before sending. After approval, capture status, provider ID
and response latency from request start. Report delivery and read receipt
times separately on webhook and WebSocket with `outbound_probe.py report`,
and verify the phone actually received the files. The current GoWA setup
does not emit API-send message echoes by default; use the returned IDs,
receipts and stored history without restarting the session. Keep handset
notifications/opens and elapsed time from request start distinct. Report
webhook vs WS receipt skew and, where source logs allow correlation, HTTP
forward/ack time. Use cgroup samples plus disk snapshots for the live phase.

### Preflight results

- Bi3Li's existing content validators accepted all **seven** local fixtures:
  the JPEG, H.264 MP4, Opus voice sample, PDF and three additional vehicle
  JPEGs. This checks actual bytes and file formats, not GoWA's delivery.
- The existing audio normalizer produced a **3.78 s, 16 kHz, mono, 16-bit
  PCM WAV**. The existing provider returned a transcript from an isolated
  **local fihrIA-ASR** server; the combined check took **2.82 s** wall time.
  It captured “synthetic voice note 1 2 6 2” but misheard the opening and
  labeled the synthetic English sample as Darija. This is compatibility
  evidence, not accuracy validation.
- A future adapter would resolve media by device, chat and GoWA message ID;
  the existing Meta worker expects a Meta media ID and location. Normalized
  GoWA `media_info.ptt` would need to carry the existing voice flag for
  automatic transcription. No adapter or Bi3Li database integration was tested.

### Actual live media and API results

All four inbound items arrived once on each channel with matching IDs and
metadata. Each authenticated download matched GoWA's reported length and
advertised SHA-256; each unauthenticated request returned `401`. All four
downloads passed Bi3Li's format and content validation in scratch storage:

| Inbound | Bytes | Details |
|---|---:|---|
| Voice note | 21,118 | OGG Opus, `ptt=true`; normalized to 8.854 s of 16 kHz mono PCM and yielded a nonempty transcript from isolated local fihrIA-ASR. |
| Photo | 113,725 | JPEG, 900 × 1,600. |
| Video | 2,697,819 | MP4, 576 × 1,024; GoWA reported 20 s. |
| PDF | 213,444 | Valid PDF. Matched the WhatsApp media hash; differed from the proposed 1,385-byte lab fixture. Original handset file integrity was not established. |

Only the JPEG had a media-specific HTTP `Content-Type`; the other three
downloads returned `application/octet-stream`. A future adapter must validate
the bytes using normalized, authenticated media metadata rather than rely on
the file response header alone.

All six approved sends returned HTTP 200 and a unique message ID on the
first request. GoWA PostgreSQL contained one outbound row per ID. Delivery
and read receipts covered all six IDs on both channels, and the voice note
also received `played`. The six reads arrived in one batched receipt on
each channel. All captured webhooks were first attempts with no duplicate or
missing channel copies for these IDs. API-send message echoes were absent
under the current configuration.

| Local span | Samples | Median | p95 / max |
|---|---:|---:|---:|
| Inbound media: GoWA forwarding log → webhook arrival | 4 | 1.43 ms | 2.09 ms |
| Inbound media: webhook arrival minus WebSocket arrival | 4 | 2.30 ms | 3.43 ms |
| Inbound media: forwarding log → success log | 4 | 14.14 ms | 22.78 ms |
| Outbound: request start → API acceptance | 6 | 864 ms | 965 ms |
| Outbound: request start → webhook delivery receipt | 6 | 1.15 s | 1.40 s |
| Outbound: request start → webhook read receipt | 6 IDs, 1 read batch | 15.26 s | 23.35 s |
| Outbound delivery receipt: webhook arrival minus WebSocket arrival | 6 | 3.71 ms | 6.70 ms |

The read interval includes human interaction. The four inbound forwarding
observations start after GoWA has processed the incoming event and do not
measure handset-to-GoWA latency or time spent downloading incoming media.

| Phase | GoWA CPU / RAM median–peak | PostgreSQL CPU / RAM median–peak |
|---|---:|---:|
| Inbound first-to-last media window, 37.6 s sampled (36 readings each) | 2.16% / 19.08–23.93 MiB | 8.60% / 38.83–42.89 MiB |
| Explicit authenticated downloads, 2.1 s sampled (3 readings each) | 10.37% / 24.92–26.34 MiB | 8.82% / 39.10–39.31 MiB |
| Six API sends, 16.3 s sampled (16 readings each) | 6.25% / 32.34–50.82 MiB | 8.48% / 42.73–43.21 MiB |

CPU is a share of one logical core. The GoWA statics volume grew from 0 to
2,984 KiB after media receipt, then to 5,968 KiB after explicit downloads,
consistent with GoWA storing another copy of the retrieved media. It did not
grow further during the API sends. PostgreSQL's directory grew from 68,516
to 68,652 KiB across the observed media and outbound phases (including WAL).
These short test windows do not establish production capacity.
