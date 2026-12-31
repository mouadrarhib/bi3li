# Production capacity and voice transcription verification

Milestone 12.5 benchmarks ordinary Bi3Li request paths against the existing
`staging-12.4` Compose images. It does not modify application limits, the
transcription model, or the production architecture.

## Reproduce locally

Use local Linux Docker with cgroup v2, the four staging images and the pinned
fihrIA-ASR GGUFs from [Deployment](deployment.md). Use the backend development
environment and host FFmpeg/ffprobe. Choose CPU IDs on distinct physical cores
where possible (`lscpu -e=CPU,CORE`). Run the sizing profiles one at a time.
Each invocation uses a fresh database and a private certificate for the mock
provider. The driver uses loopback HTTPS and leaves only the synthetic named
volumes after stopping its project. Use a new output path per invocation.

```sh
backend/.venv/bin/python deploy/capacity-benchmark.py \
  --sample /path/to/short-spoken-sample.wav --cpus 0,1 \
  --output /tmp/bi3li-2cpu.json
backend/.venv/bin/python deploy/capacity-benchmark.py \
  --sample /path/to/short-spoken-sample.wav --cpus 0,1,2,3 --paced-peak \
  --output /tmp/bi3li-4cpu.json
```

An independent quality run additionally requires PyArrow in the environment that
fetches the public research clips. The fetcher downloads only evaluation sources
and writes the audio and human references to a local directory; the application
and provider fixture do not use the internet during inference.

```sh
python deploy/capacity-quality.py /tmp/bi3li-quality
backend/.venv/bin/python deploy/capacity-benchmark.py \
  --sample /path/to/short-spoken-sample.wav --cpus 0,1 \
  --volumes --quality /tmp/bi3li-quality/manifest.json --recovery \
  --output /tmp/bi3li-quality-and-recovery.json
```

`--volumes` with no values skips the traffic days. `--volumes 60 --spacing 10`
replays a smaller, paced peak with five concurrent messages approximately
every ten seconds; `--paced-peak` adds that case to the regular run.
Use a different `--port` and `--proxy-subnet` for
independent projects that need to run at the same time. Avoid CPU or storage
contention across projects when comparing performance.

## Method and interpretation

- The 2-CPU/4-GiB profile allows 3,808 MiB across steady services and
  4,096 MiB including maintenance/migration limits. The 4-CPU/8-GiB profile
  allows 6,208/6,720 MiB respectively. All services in each profile share the
  same CPU set, retain individual CPU quotas, and cannot swap beyond their RAM
  caps. These are **container limits on a local workstation**; the host kernel,
  Docker, load client and backup encryption are outside that allocation.
  ASR has two compute threads and a 2 GiB cap in the small profile, and three
  threads and a 3 GiB cap in the larger profile. Both use one shared ASR slot.
- The 100/300/600-message volumes are sequential on each profile. Each is
  delivered in three compressed waves (20%/60%/20%), alternating batches of
  five simultaneous requests with one-second spacing plus two short gaps.
  This is a burst and backlog stress test, not a wall-clock business day.
  Mix: 70% text, 20% voice and 10% image, across 60 synthetic contacts in one
  tenant. Voice uses the same short sample repeated to approximately 6, 16
  and 31 seconds; PNGs are approximately 0.3 and 1.2 MB. The three same-account
  clients cycle inbox, history, Client Fiche, Pilotage and audio/image downloads
  while intake and transcription run. The application’s rate limits remain
  enabled. The cases do not model multiple active tenants or long-lived inboxes.
- The driver measures webhook HTTPS wall time, WebSocket receive time from
  submission, and p50/p95/max latency for successful HTTP calls only. HTTP
  outcomes are counted separately. Durability is checked against the exact
  set of acknowledged webhook IDs in PostgreSQL. Worker counts distinguish
  stored media, completed transcription and retries. Estimated ASR queue wait
  is completion timestamp minus enqueue timestamp minus measured
  conversion/provider runtime. Upload-to-result time is a separate metric.
  These measurements include PostgreSQL and local TLS but
  exclude internet RTT, browser rendering and real external provider latency.
- The recovery scenario exercises the actual filesystem lock with automatic
  inference in flight, ASR-only memory exhaustion, a killed transcription
  worker, and replay after the real encrypted backup. The backup briefly
  stops API/web/worker writes to pair the database restore point and media
  archive. The fixture records first attempts separately from webhook replays
  with the same IDs. This deliberate write pause is part of the measurement.
- CPU, throttling, memory and block I/O come from the service cgroups. Memory
  includes file cache; the working-set column excludes inactive file cache.
  Peaks are sampled about every 400 ms. Block I/O is not the same as allocated
  storage or application media bytes. The operating system can share file
  cache and its cache state can differ between runs.
- Fixed human speech references are scored separately on the same pinned
  ASR model through the normal media and automatic transcription path. WER
  and CER are pooled edit counts divided by total reference words and
  non-space characters in each group. Case, punctuation and combining marks
  are stripped; there is no translation, numeric equivalence, or Arabizi
  transliteration. A failed clip counts as an empty hypothesis. These
  sources are a targeted pilot sample and are not verified to be absent from
  the model's training data.

### Benchmark host

Local Linux x86-64, Intel Core i7-8550U (4 physical cores, 8 logical CPUs),
cgroup v2 and Btrfs-backed Docker storage. The CPU sets selected one logical
CPU per physical core. The sustained two-CPU run and the quality/fault
fixtures used distinct CPU sets but shared storage and host thermal limits.
The four-CPU run was sequenced after both. The local load generator, mock
network RTT, disk/cache state and hardware cannot reproduce a shared VPS
hypervisor or its storage contention.

### Quality sources

| Group | Frozen sampling | Source |
|---|---|---|
| Moroccan Darija | Six distinct utterances across six speakers | [Darija ASR 6-Speaker Benchmark](https://huggingface.co/datasets/abnajlae/darija-asr-benchmark-6speaker/tree/9ff812c51f18c42d659369a227141bdd157faf2e), research-use terms |
| Darija/French code-switching | Six recordings across the same six speakers; distinct audio from the Darija group | [Darija ASR 6-Speaker Benchmark](https://huggingface.co/datasets/abnajlae/darija-asr-benchmark-6speaker/tree/9ff812c51f18c42d659369a227141bdd157faf2e), research-use terms |
| French | Six recorded banking queries | [PolyAI MInDS-14, fr-FR](https://huggingface.co/datasets/PolyAI/minds14/tree/40ce77cb32a384e4d50a568e1ec39ac804019d33), CC BY 4.0 |
| Arabic | Six read Classical Arabic clips | [MBZUAI ClArTTS](https://huggingface.co/datasets/MBZUAI/ClArTTS/tree/2f6e820abba8b5168b346c43479a324d8d37e35a), CC BY 4.0 |

The quality set does not establish accuracy for Moroccan sales conversations,
background noise, call recording, or 60–120 second WhatsApp voice notes.
Retain audio playback and treat the transcription as an aid when confirming
commercial details such as prices, addresses or quantities.

### Measured recognition quality

All 24 independent recordings completed through the automatic pipeline at
two logical CPUs and one shared ASR slot. Model: fihrIA-ASR 0.6B Q4_K_M with
the BF16 audio projector; the performance loops and quality recordings did
not share audio. RTF is processing seconds per audio second; below 1 means
faster than real time.

Measured model SHA-256 prefixes: `1d73087f5eb6` (model) and `2391de296c0a`
(projector). The repeated-audio publisher sample was 3.11 seconds before
looping and encoding.

| Group | Clips completed | Word edits / reference words | WER | CER | Median RTF |
|---|---:|---:|---:|---:|---:|
| Moroccan Darija | 6/6 | 26/65 | 40.0% | 16.2% | 0.79 |
| Darija/French mixed | 6/6 | 14/49 | 28.6% | 13.6% | 0.79 |
| French | 6/6 | 11/85 | 12.9% | 5.1% | 0.81 |
| Classical Arabic | 6/6 | 5/54 | 9.3% | 2.8% | 0.87 |

The quality run processed 127.5 seconds of speech. The ASR container used
164.4 CPU-seconds and reached its 2.00 GiB charged-memory cap (1.98 GiB sampled
working set) without an OOM kill. The independent clips show why a
repeated-audio RTF should not be used as a capacity guarantee. Darija and
code-switching need human review; expanding this sample to consenting Moroccan
speakers and realistic phone acoustics is more useful than treating six
recordings per group as a language-wide accuracy estimate.

## Local Docker measurements

### Intake and application

Successful requests only, **p95 in milliseconds**. WebSocket timing is from
webhook submission to receipt of the corresponding message event.

| Profile | Inbound | Webhook | Inbox | History | Fiche | Pilotage | WebSocket | Audio | Image |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2 vCPU / 4 GiB | 100 | 195 | 368 | 822 | 858 | 1,473 | 275 | 308 | 258 |
| 2 vCPU / 4 GiB | 300 | 603 | 228 | 140 | 196 | 864 | 646 | 220 | 236 |
| 2 vCPU / 4 GiB | 600 | 248 | 257 | 158 | 205 | 839 | 302 | 148 | 190 |
| 2 vCPU / 4 GiB | 60 paced | 199 | 103 | 76 | 99 | 482 | 247 | 79 | 114 |
| 4 vCPU / 8 GiB | 100 | 341 | 135 | 96 | 103 | 268 | 363 | 81 | 159 |
| 4 vCPU / 8 GiB | 300 | 223 | 254 | 227 | 316 | 584 | 268 | 197 | 197 |
| 4 vCPU / 8 GiB | 600 | 228 | 140 | 86 | 114 | 352 | 278 | 100 | 127 |
| 4 vCPU / 8 GiB | 60 paced | 217 | 176 | 88 | 84 | 232 | 243 | 60 | 105 |

### Voice and resources

| Profile | Inbound | Voice completed | Processing p95 | Queue wait p95 (est.) | End-to-end p95 | Drain after intake | Mean cores used | ASR charged memory peak |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2 vCPU / 4 GiB | 100 | 20/20 | 11.23 s | 61.23 s | 73.92 s | 78.69 s | 1.86 | 1.81 GiB |
| 2 vCPU / 4 GiB | 300 | 60/60 | 13.82 s | 206.14 s | 216.12 s | 227.40 s | 1.91 | 1.84 GiB |
| 2 vCPU / 4 GiB | 600 | 120/120 | 14.53 s | 465.10 s | 472.49 s | 497.88 s | 1.92 | 1.85 GiB |
| 4 vCPU / 8 GiB | 100 | 20/20 | 5.41 s | 21.67 s | 27.54 s | 27.64 s | 2.88 | 1.80 GiB |
| 4 vCPU / 8 GiB | 300 | 60/60 | 6.20 s | 73.31 s | 82.20 s | 91.43 s | 3.15 | 1.84 GiB |
| 4 vCPU / 8 GiB | 600 | 120/120 | 5.76 s | 146.33 s | 150.65 s | 161.70 s | 3.26 | 1.85 GiB |

The two-CPU compressed suite persisted **1,000/1,000 webhooks**, stored
**300/300 attachments**, emitted **1,000/1,000 corresponding message events**,
and completed **200/200 transcriptions** without a retry. At 600 inbound,
the API stayed responsive while the ASR queue's p95 wait reached 7.75 minutes.
The server used about 96% of the two selected CPUs on average; the ASR
container peaked at 1.85 GiB charged RAM and the sampled peaks summed across
the containers were 2.79 GiB. Block I/O across the three compressed
cases was 116, 132, and 361 MiB. Repeated-clip median RTF was 0.26–0.30.
The three observers received a combined 52 `429`s on Fiche and Pilotage
across the compressed two-CPU suite; inbox, history and media had no errors.

The four-CPU compressed suite also persisted **1,000/1,000 webhooks**, stored
**300/300 attachments**, emitted **1,000/1,000 corresponding message events**,
and completed **200/200 transcriptions** without a retry. The driver observed
**22.5 / 21.7 / 23.6** completed voice jobs/minute and **55.4 / 68.4 / 71.9**
stored media/minute from each cohort's first arrival or enqueue through its
last completion. At 600 inbound, estimated peak pending voice depth was 63.
Repeated-clip median RTF was 0.15–0.16. The largest case used an average
of 81% of the four selected CPUs. Summed per-service memory peaks were
2.63 GiB; total block I/O per case was 30, 149, and 261 MiB. The three
observers saw 44 owner-level `429`s across Fiche and Pilotage, with no inbox,
history or media errors. Neither profile had a cgroup OOM kill during the
normal traffic suite.

The paced runs offered approximately 29 inbound/minute. Each profile stored
all **60 messages and 18 media files**, emitted **60/60 message events**, and
completed **12/12 voices**. The 2/4-CPU estimates at p95 were, respectively:
0.92/3.99 s to publish a media file, 10.96/5.06 s of voice processing,
2.63/2.14 s queue wait, and 13.53/10.44 s end to end for a voice note.
Media publication is governed by worker polling phase as well as CPU;
these single runs do not establish a capacity ranking for download lag.
There were no webhook errors. On each profile, 9/69 Fiche and 9/69 Pilotage
requests hit the shared owner-level limit; no inbox, history, or media
request was rejected.

After all 1,000 synthetic inbound messages had reached the two-CPU database,
while the final ASR backlog was still draining, the application database was
11.6 MiB, the PostgreSQL data directory including WAL was 82.9 MiB, and the
media volume used 82.2 MiB of filesystem blocks. PostgreSQL had generated
20.2 MiB of WAL since initialization. After the 1,060-message four-CPU
suite (including the paced run), the database used 11.8 MiB, the media
volume 87.0 MiB and generated WAL 19.8 MiB. These are fresh-fixture numbers;
filesystem allocations and retained WAL/base backups must be budgeted
separately.

### Overload, restart and backup

- With the transcription worker stopped, eight voice files and eight
  images finished ingesting together. All eight voice files remained
  byte-identical and playable with `Range` requests while jobs were pending.
- Lowering only the ASR container to **128 MiB** produced **two cgroup OOM
  events**. The manual transcription request returned **503** while a new
  signed webhook persisted and previously queued audio still played.
- A real automatic inference held the single shared slot. A simultaneous
  manual request returned **429** with `Retry-After: 2` and the capacity error.
  After SIGKILL and restart, a manual request succeeded; all eight queued
  jobs finished. The interrupted job completed after **321 s**, including
  the normal lease expiry and one retry.
- A real encrypted backup under traffic completed in **33.83 s**. Of 65
  first webhook attempts, **30 succeeded and 35 could not connect** during
  the backup's write pause. The clients also saw HTTP connection errors and
  WebSocket reconnects. All 35 replays with the original IDs succeeded,
  so **65/65** persisted; replaying one already accepted ID made no duplicate.
  The audio still matched after the backup. The encrypted files, including
  archived WAL in that fixture, occupied **14.9 MiB**. This run demonstrates
  why backups belong in a maintenance window even on a healthy host.

The successful recovery run followed two fixture corrections: Compose cannot
start a worker with a paused ASR dependency, and the mark-read request needs
the current read version. No production behavior was changed to make the
probes pass. The existing transcription and WhatsApp unit suites passed
**145 tests**. Scoped Ruff and `git diff --check` also passed.

## Minimum practical VPS tiers

These are **sizing recommendations from local measurements**, pending a
repeat on the chosen host and with longer production-like inboxes and voice
notes. The benchmark used synthetic providers and no DeepSeek or live
outbound dispatch.

| Inbound/day | Minimum practical starting tier | Why |
|---:|---|---|
| 100 | **2 vCPU / 4 GB for a monitored pilot; 4 vCPU / 8 GB for production** | The 60-message paced peak passed the successful-call latency targets on two CPUs. The independent speech set reached the 2 GiB ASR cap, and the compressed 100-message run breached some application latency targets. Move directly to four CPUs if voice or interactive latency is critical. |
| 300 | **4 vCPU / 8 GB** | In the compressed test, voice p95 end to end improved from **216 s to 82 s**; the four-CPU tier also met the successful-call latency targets. |
| 600 | **4 vCPU / 8 GB for the tested mix, with queue alerts** | The larger tier kept app p95 under target while compressed voice p95 fell from **472 s to 151 s**. The paced run stayed under 11 s. If the business requires two-minute voice results even for compressed bursts of this size, the four-CPU profile does not establish that guarantee. |

An 8 vCPU / 16 GB tier was not needed for these starting recommendations and
was not benchmarked. No architectural change is indicated by the paced
results. If sustained peaks or longer notes breach the queue targets,
benchmark with extra CPU and memory and compare with isolating ASR so it
cannot contend with interactive traffic. More RAM alone will not shorten a
serial inference queue, and changing the VPS tier will not remove the
application's owner-level `429`s.

No production network latency, provider retries, host failover, real VPS
performance, long-term thermal behavior or data growth was tested. Confirm
actual audio durations, concurrent operators, language mix and retention
before treating these recommendations as a production capacity guarantee.

## Operating targets and sizing rules

Use these as pilot acceptance targets before comparing a commercial host:

- No missing acknowledged inbound messages, corrupt media, duplicate
  messages, or outbound dispatch. For successfully admitted requests under
  ordinary peak traffic: p95 webhook, inbox, history, Fiche and media under
  500 ms; p95 Pilotage and WebSocket from submission under 1 s. Track `429`
  separately so a quick rejection cannot improve the latency result.
- Start at `ASR_CONCURRENCY=1`. The same filesystem slot covers manual and
  automatic conversion/inference. Watch the age of the oldest queued voice:
  aim for end-to-end p95 under two minutes in ordinary peaks, warn at five
  minutes (the existing Operations default), and investigate any backlog
  still growing ten minutes after a burst. Size a voice queue alarm in
  **minutes of work** using `pending count ÷ measured clips/minute` when
  arrivals have stopped. Allow for longer notes and continuing arrivals. Do not
  silently drop an already acknowledged voice message to enforce a queue cap.
- Rebenchmark faster CPUs, more memory, or separate ASR when peak-window
  CPU remains above 75% for 15 minutes alongside queue/latency breaches, ASR
  working memory repeatedly exceeds 85% of its cap, or the host reports an
  OOM kill. Keep at least 15% filesystem free (the existing default) and
  include WAL growth during stalled archiving. Raising shared slots does not
  make the existing single automatic worker run two jobs at once. Confirm
  user-facing latency and memory with real manual/automatic overlap before
  increasing `ASR_CONCURRENCY`.

A reasonable starting warning is 30 pending notes or five minutes for the
oldest job, whichever comes first. Re-evaluate with a week of actual duration
and peak-arrival observations. Alert immediately on process restarts under
memory pressure, an unexpected rise in media errors, or a missed durable write.

Record first-attempt webhook failures and the longest intake interruption
around every backup. Schedule the existing backup in a low-traffic window;
only rely on provider replay after confirming its behavior in a separately
authorized environment. If the business needs uninterrupted intake through
that window, treat that as a measured recovery requirement before changing the
backup design.

### Storage extrapolation

At the test mix, 100 inbound messages stored about 8.4 MB of media. Scaling
that mix linearly gives the following decimal-GB estimates. They exclude
database rows and indexes, logs, OS/container images, models, quarantine,
WAL, and encryption overhead. The full-snapshot column bounds media alone
for 30 nightly sets at steady state; it is not incremental storage.

| Inbound/day | Per day | 90 days live | 30 nightly media snapshots |
|---:|---:|---:|---:|
| 100 | 8.4 MB | 0.76 GB | 22.7 GB |
| 300 | 25.2 MB | 2.27 GB | 68.1 GB |
| 600 | 50.5 MB | 4.54 GB | 136.2 GB |

Begin with at least 40 GB of live SSD for a small pilot (80 GB for larger
workloads or if backup staging shares the filesystem). On a **separate
encrypted repository**, provision at least 40/100/200 GB respectively, then
increase to keep 15% free once real base-backup and archived-WAL growth are
known. A second full repository copy needs its own budget. The measured media
mix alone does not justify increasing the existing 10 GB live media quota or
changing retention; measure growth and act before reaching either limit.
