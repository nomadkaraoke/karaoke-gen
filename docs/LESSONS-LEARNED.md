# Lessons Learned

Key insights for future AI agents working on this codebase.

> **Full archive**: For detailed code examples and extended explanations, see [archive/2026-01-09-lessons-learned-archive.md](archive/2026-01-09-lessons-learned-archive.md)

---

## Re-syncing one `<audio>` to another with a tight tolerance makes Firefox play choppy (Dec 2026, v0.308.2)

The backing-level preview kept a backing-only `<audio>` on the clean stem by seeking it whenever drift passed
40 ms, checked on every `timeupdate`. Firefox lands a seeked element ~80 ms behind, so each correction caused the
next: 51 seeks (each a `waiting` stall) in 15 s. When slaving media elements, use a tolerance of ~100 ms or more and
never check drift while the slaved element is still `seeking`. After one settled seek, two elements playing at the
same rate stay within a few ms on their own. Rate nudging (`playbackRate` ≈1.0x) was worse in Firefox: every rate change
added its own lag. Repro harness: two `<audio>` tags, log drift + `seeking` count in Playwright Firefox.

## `pulumi.FileArchive` packed `__pycache__`, so every checkout saw phantom drift (Nov 2026, v0.297.4)

The runner-manager function was applied from a worktree that had just run its tests, so the deployed zip held
`__pycache__/*.pyc`. `FileArchive` hashes every file in the directory, so a clean checkout of main then previewed
"replace source + update function" with byte-identical code, which looked like unmerged work. Cloud Function
sources are now built with `modules/source_archive.clean_source_archive()`, which packs source files only. Use it
for any new function. To tell real drift from this kind, compare the live zip
(`gcloud functions describe ... buildConfig.source` → `gcloud storage cp` → `unzip -l`) against the checkout.

## An AI "correction" nothing can confirm is a guess: ground it in real data (Nov 2026, v0.294.0)

At a live kjbox night a singer typed "Cole Phillips – Roll of Dice", a 2025 release missing from the
July 2025 Spotify snapshot, from MusicBrainz and from KaraokeNerds. Gemini "corrected" it to the
more familiar phrase "Roll of the Dice", and `resolve_and_tidy` shipped that as confident:
"No catalog match → AI verdict unchanged". After the singer tapped "keep what I typed", the make
wizard's full judge did it again. The job came out titled wrong (`f01c9997`) even though the audio
search had found the real track on Spotify at score 1.0.

The LLM is weakest exactly where our data is thinnest: new releases and small artists. So silence
from the catalogue is not evidence for the AI's answer. Fix: a live Spotify search (decide partner
route, client-credentials, cached, 429 circuit breaker) confirms the typed song before Gemini. Any
AI correction must name a song the catalogue or Spotify actually has, otherwise it is
`confident: false` (offered, never applied). When a real data source is cheap and fresh, ask it
before asking a model, and check what the model says against it.

## A lazy import on the loop can stall it for 15s: the image had no precompiled bytecode (Oct 2026, v0.282.1)

The hourly `process-stale-reviews` cron stalled the API loop 10–15s, 4 times in 2 days. The culprit was `internal.py:670`: a lazy `from backend.services.conversion_emails import ...` inside an `async def`. The stall stack ended in `importlib … _write_atomic`. The backend Dockerfile never ran `compileall`, so the first import on each instance compiled the module and wrote a `.pyc` on the event loop, on a CPU-throttled instance.

**Fix:** import at module top, and `RUN python -m compileall` over `/app/backend` and `/app/karaoke_gen` in `backend/Dockerfile`. decide had the same lesson for its cold start (decide #167).

**Also in this round:** the audio-editor routes ran ffmpeg and GCS transfers on the loop (10s per edit). `BLOCKING_CALLS` in `test_no_blocking_async_routes.py` now includes `apply_edit`, `get_metadata_from_gcs`, `upload_file` and `download_file`.

## A stateful fake backend finds bugs that static mocks can't (Oct 2026, v0.275.0)

The first run of the local-stack suite (real API on the emulators, fake workers) found that every job confirmed at "This song is longer than expected" would stall forever. `confirm-duration` moved the job to `separating_stage1`, which can only move on to `separating_stage2`, and the lyrics worker only advances jobs from `PREP_PHASE_STATUSES`. No unit test could see it: each one checked its own half (the route asserted it set `SEPARATING_STAGE1`, and the screens gate tests asserted the prep statuses). Only walking a job across the boundary did. No production job had confirmed a duration yet.

- **Lesson:** for any new job state or transition, add a scenario or journey to `frontend/e2e/local-stack/`. It costs seconds and runs the real routes and state machine.
- **Gotcha for env-flag seams:** check flags with `is True` (see `fake_workers_enabled`). Hundreds of unit tests patch `settings` with a `MagicMock`, and a plain `if settings.fake_workers:` is truthy on a mock, which would silently swap real code for the fakes in those tests.

## User uploads sat under a 7-day-expiring prefix — inputs are irreplaceable (Oct 2026, v0.268.2)

Every upload lands in `uploads/{job_id}/`, which had a bucket lifecycle **delete after 7 days**. Only
the audio worker (stem separation) copied the mix to `jobs/{id}/input/`, best-effort. Bring-your-own-
instrumental jobs (all tenant jobs) skip separation, the uploaded instrumental was only staged at
render time, and lyrics/style uploads were never copied — so a job left in review >7 days, or
re-rendered after 7 days, 404'd on its own input (randy-vild re-renders, 2026-10-08). Firestore also
showed 64 completed Jan–Feb 2026 consumer jobs whose mix is gone for good (no S3 copy: the off-site
sync only ever covered `jobs/`, `tenants/`, `themes/`).

- **Rule:** anything a user gave us is never under an expiring prefix once a job exists. Every
  pipeline worker calls `input_persistence.ensure_job_inputs_persisted` on entry (server-side copy of
  `uploads/{id}/**` → `jobs/{id}/input/**` + repoint every job field); `uploads/` now expires after
  180 days as a pure staging area. `jobs/{id}/input/` is KEEP-forever in `storage_retention`.
- **Don't confine persistence to one stage**: inputs arrive late (conformed instrumentals, style
  uploads) and stages get skipped per job type. Make it idempotent and call it everywhere.
- **Lifecycle rules are data-retention policy**: review them like deletes — a `matches_prefixes`
  entry is a silent `rm -rf` on a timer.
- Recovery that worked: originals in Andrew's Dropbox, pulled GCP-side (Cloud Shell) via the
  folder's existing shared link (the backend Dropbox app lacks `files.content.read`, but
  `sharing.read` + `sharing_get_shared_link_file` works), conformed instrumentals re-derived
  deterministically with `conform_instrumental` and checked against `state_data.instrumental_conformed`.

## Public-repo CI artifacts published the real test card and the admin token (Oct 2026)

Investigating E2E Daily #200 ("Stage 1 failed", Stripe self-heal "not needed") showed two things:

- **The failure was the issuer declining the card** (`confirm` → 402 `card_error/generic_decline`,
  likely a fraud hold after ~8 live $0.50 charges in a day), but the self-healing runner treated it
  like a layout change: 90s verify wait, then 6 Gemini calls "re-entering" a correct form. Detect
  non-recoverable outcomes from the network (the confirm response), not from the UI, and abort.
- **Every run's artifacts held the full card number/expiry/CVC** (manual screenshots, Playwright
  auto-screenshots, videos, `error-context.md` ARIA snapshot, DOM dump) **and `X-Admin-Token`**
  (trace network logs) — in a public repo, downloadable by anyone signed in to GitHub. `::add-mask::`
  only protects *logs*, never artifacts. Fix: scrub before every upload (`e2e/scripts/scrub-artifacts.mjs`),
  traces off on CI, masked screenshots. All 140 existing e2e artifacts were deleted; the exposed admin token
  and test card must be rotated.

## One event loop per instance: `async def` without `await` is a whole-instance freeze (Oct 2026, v0.264.0)

The "servers unavailable" banner (49 episodes in 2 weeks) was mostly the API's own event loop freezing for 20-45s. Each episode hit 2-3 browsers in the same second, and only ~7 of 28 were near a deploy. Signature in the request logs: every request on the instance, `/api/health` included, completes at the same moment.

- **The timestamp of a long-latency Cloud Run request log is its START time.** Requests that started at different times but all *end* together (start + latency is constant) mean the loop was blocked.
- **A BackgroundTask that is an `async def` runs ON the loop.** The screens worker did 4K PIL renders, GCS transfers and ffmpeg transcodes there. Under `--cpu-throttling` it also ran CPU-starved after the response. Fix: await it inline in the Cloud Tasks request, with heavy steps in `asyncio.to_thread`.
- **First `import matplotlib.pyplot` on a fresh instance builds the font cache.** With the Noto font set that was 20-40s of GIL-holding CPU (17 of 28 episodes). Pre-build it in the image (`MPLCONFIGDIR`) and import pyplot lazily. Moving the import to a thread alone wouldn't help, because the build holds the GIL.
- **`async def` route + zero awaits = sync I/O on the loop.** 161 such routes existed. A plain `def` route runs in FastAPI's threadpool. The AST guard `backend/tests/test_no_blocking_async_routes.py` fails CI on new ones.
  - The inverse also fails: a `def` route that calls `asyncio.create_task`/`get_running_loop`. In the threadpool, that raises, or silently does nothing if the `RuntimeError` is swallowed (`rate_limits.trigger_youtube_queue_processing` did exactly that).
- **Moving a handler into the threadpool removes the implicit per-instance serialization.** A never-awaiting `async def` used to run start-to-finish uninterrupted, so non-transactional check-then-write code (a double-clicked Cancel refunding twice, a double Complete) was safe on one instance. `backend/utils/keyed_lock.py` restores that: `JobManager.transition_to_state`/`cancel_job` lock per job, `UserService.add_credits` per user. Also grep for `await <converted handler>(`; the guard test checks this now (it found `admin.update_job` awaiting `delete_job_outputs`).
- **Watchdog vs `--cpu-throttling`:** an idle instance gets no CPU between requests, so a gap with the loop parked in `select()` is not a stall. The watchdog drops all-idle samples.
  - Throttling can also freeze the process **mid-callback** (v0.268.1). On 2026-10-08 that produced a 30s ERROR "stall" in asyncio's `get_debug` on an instance with no request in flight. The signature: the watchdog thread itself oversleeps (≥2s) while the process uses almost no CPU (`time.process_time`). A blocking I/O call releases the GIL, so the watchdog still wakes on time. GIL-hogging CPU work burns CPU. So that frozen time is subtracted from the stall, and no sample is logged for it. A stall whose culprit is pure asyncio internals, with no app frame, is usually this.
  - Partial throttling gives the watchdog an occasional time slice, so its wake gap stayed under the original 2s threshold. In 24h, 126 of 128 asyncio-internal stalls (mostly 1-2.5s) had no request waiting on them. Overlapping requests took milliseconds, because they were the requests that brought the CPU back. The threshold is now 0.75s (3 missed 0.25s ticks; v0.268.2). Measured wake gaps stay ≤0.27s with the loop blocked on sync I/O, Python CPU work or C-extension CPU work. To check that a stall class is harmless, compare each stall window with that instance's request logs. A request waited if it **started before the stall really ended**. The `ended` log lags the real end by up to one watchdog tick (0.25s), so harmless "overlaps" show up as a request starting ~0.26s before the logged end and finishing in ~4ms: it's the request that brought the CPU back.
  - The 2 user-felt ones were cold-start `importlib` stalls (4-15s) from routes that lazily import modules pulling in `httpx`. Lifespan startup now imports `main._LAZY_ROUTE_IMPORTS` in a worker thread before readiness. A background warmup thread alone would still race the first request.
- **An `await` somewhere in the handler doesn't make its other calls safe** (v0.267.1). `mark_uploads_complete`, `create_job_with_upload_urls` and others awaited `request.json()`, so they passed the guard, yet called `check_dropbox_credentials()` inline. When the Dropbox token had expired, that did an HTTP refresh plus a Secret Manager write and version cleanup on the loop, a 16s freeze. `trigger_gdrive_validation_endpoint` froze 5-10s after every job (OIDC fetch + POST). Both are now behind `asyncio.to_thread`, and the guard's `BLOCKING_CALLS` denylist fails CI if a known-blocking function is called directly in an `async def` route. Add to the denylist when the watchdog names a new culprit.
- **Mostly-sync routes that await one trigger** (v0.268.1). `complete_review` (21s corrections `upload_json`), `create_job_from_search` (theme prep), and the `recover_stuck_jobs` / `retry_pending_render_jobs` crons (~260 stalls/week from Firestore scans) each awaited a worker trigger, so the guard passed them. Their bodies now run in a worker thread, and the trigger coroutines go back to the API loop with `backend/utils/loop_bridge.run_on_loop` (`run_coroutine_threadsafe`, 120s timeout), so loop APIs inside the triggers still work. Bodies that call `run_on_loop` run on their own pool (`run_in_body_thread`), not the default executor. Otherwise they could hold every default-pool thread while the coroutines they wait on need one, a deadlock. Watch out for an `async def` helper with no awaits inside, such as `_validate_audio_durations` (2 downloads + 2 decodes) or the YouTube queue's `_process_single_upload` (a whole upload): it's sync work on the loop with an async signature. To rank culprits, group `EVENT_LOOP_STALL in progress` stacks by their first `api/routes/` frame.
- **Auth, middleware and job logs were blocking the loop too** (v0.278.14). Over 7 days of stall stacks (2026-10-12→19), the top app-level sources were:
  - the in-process screens worker and preview encodes, through their job-log handlers. Every log line was a sync Firestore write (`append_log_to_subcollection`);
  - `require_auth`, through `validate_token_full`. That is a sync Firestore session read on **every** authenticated request;
  - `require_review_auth` (`get_job`);
  - the tenant middleware (`get_tenant_config`, a GCS read on a cache miss).

  Job-log writes made on the API loop now go to one background thread (`backend/services/log_write_offload.py`). They stay inline in worker threads and Cloud Run Jobs, where nothing else waits on the loop. The auth dependencies and tenant middleware use `asyncio.to_thread`. The guard now holds every `async def` in `api/dependencies.py` and `middleware/` to `BLOCKING_CALLS`, not just decorated routes. Still on the loop: about 70 direct `get_job`/`update_job` calls in `async def` routes. Each is a single 50-200 ms Firestore round-trip and rarely shows up in the watchdog. Move them when one does.
- **The reference-lyrics relevance filter undercounted repetitive songs** (2026-10-19). Anchor coverage credits a repeated phrase once, so correct references for chorus-heavy songs scored 25-30% and were dropped. On 459 jobs that was 25 sources across about a dozen songs (22 rescued; one refrain-only D&B track left out), e.g. Wolfmother "Apple Tree" (job 5c1d24eb). `correction/relevance.py` now rescues a rejected source whose distinct-word trigram overlap with the transcription is at least 25% (with at least 20 reference trigrams, 10 matches and 15 distinct matched trigrams). The worst wrong-song pair across 491k cross-job pairs was 9.4%. It only adds sources and never rejects a kept one. A naive n-gram rule would have let "na na na"-style lyrics through at 41%, so trigrams must have three distinct words. To recalibrate, compare each job's `jobs/{id}/lyrics/*(Lyrics <Source>).txt` with its `(Lyrics Uncorrected).txt`, and use cross-job pairs as the wrong-song baseline.
- **Detection:** `backend/services/loop_watchdog.py` logs `EVENT_LOOP_STALL` with the loop thread's stack and a `culprit=file:line`. Grep for it before guessing.
- **Alert on impact, not on gaps** (v0.268.5). After the CPU-throttle discount, the stall alert still flapped. Cloud Run autoscaling starts extra instances that serve one request, then sit idle and throttled while the startup warmup thread, which spends 10+ minutes loading SpaCy, competes for slices. Every 10-40s ERROR "stall" over 4 days (11 of them) was on an instance with **zero** requests, and all had an empty culprit. A freeze advances the 1/5/15s sample schedule without sampling, so whatever happens after the thaw has no stack. The watchdog now takes a `RequestTracker`, fed by the outermost pure-ASGI `RequestTrackingMiddleware`. A stall reaches ERROR only if a request was in flight at its start or arrived during it. A request that queued during the stall is counted if it starts within the 0.5s grace window after the loop resumes. Check whether anyone waited before chasing a culprit: join `labels.instanceId` between the stall lines and the request logs.
- **Async services with sync bodies** (v0.268.7). `PushNotificationService.send_push` was an `async def` with no real awaits: a Firestore read, a `webpush` POST per device, and a Firestore update, all on the loop. The route guard can't see it because it's a service method. The watchdog caught it at 1.2s with a request waiting. The body is now `send_push_sync`, and `send_push` calls `await asyncio.to_thread(...)`. When `requests_affected>0` lines name a `backend/services/*` frame, that service method is the fix site. Also since v0.268.7: if a process freeze skips every sample point and the loop is still blocked once the process thaws, the watchdog takes one sample then, so the stall gets a culprit.

---

## Every job was uploaded to Dropbox twice (Oct 2026, v0.268.2)

`generate_video_orchestrated` runs the orchestrator's Dropbox upload (output folder minus `stems/` and `lyrics/`), then `_handle_native_distribution` builds those subfolders and re-uploaded the **whole** folder, about 400 MB again per job. The orchestrator's pass can't simply be dropped: its `result.dropbox_link` is what gets written to the job. And the subfolders can't be built before the orchestrator runs, because building them deletes simplified instrumentals that the orchestrator needs. The second pass now uses `upload_folder(..., skip_unchanged=True)`. It lists the folder once (recursively) and skips files whose Dropbox `content_hash` (SHA-256 of 4 MiB block hashes) already matches, so only the new `stems/`, `lyrics/` and model-named instrumentals go up. If the listing fails, it falls back to a full upload.

---

## Re-running the render pipeline: three ways the OLD output sneaks back in (Sep 2026, v0.253.0)

Building "re-render with the current theme" turned up three traps. Any path that re-runs screens/render/encode on a finished job (edit, visibility change, admin reset, theme re-render) has to handle all three.

1. **The encoding worker caches finished jobs by id** (in memory, `jobs[job_id]`). Resubmitting the same id while the VM is still up returns `"cached"` with the *previous* outputs. Render and encode now submit as `encoding_worker_job_id(job_id, worker_generation)` → `{job_id}_g{n}`. Every trigger bumps the generation, so re-runs are fresh, while a duplicate delivery of the same trigger still dedups.
2. **The encoder finds title/end cards with `**/*Title*.mov` across everything under `jobs/{id}/`.** Deleting `screens/title.mov` isn't enough: it then picks up the old `finals/<Artist> - <Title> (Title).mov` and splices the old intro/outro around the new video. Delete the MOVs in `finals/` too (the visibility flow deletes all of `finals/`).
3. **`outputs_deleted_at` (set by Edit) was only cleared when the re-render distributed to YouTube/Dropbox/GDrive.** Tenant and undistributed private jobs re-rendered fine but hid every download indefinitely (jobs 2579a1ea and 6452888e; the second was a customer's track, hidden for a month). Every successful render now clears it. Clear UI-hiding flags on the success path itself, never inside an optional side effect.

## Cloud Run Job start latency was the region, not our image (Sep 2026, v0.247.1)

Every us-central1 CPU Cloud Run Job (download, lyrics, encoding, error monitor, even decide's 203 MB
image on 4 CPU) waited 2-5 min between "execution created" and the container starting. The obvious
suspects were image size, lazy imports and CPU, and all three were wrong. The execution's `Started`
condition fired about 10s before the first Python log, so Python wasn't the problem. The decisive
test was a throwaway job running Google's tiny sample image in three regions:
**us-central1 4-5 min, us-east4 8-19s, us-east1 8-25s.** All four us-central1 probes started in the
same second, so executions are queued and released in batches on Google's side. Quotas were far from
their limits.

- **Separate your own startup time from the platform's first.** Compare `status.startTime`, the
  `Started` condition's `lastTransitionTime`, and the first app log line. Only the last gap is ours.
- **An A/B with a trivial image across regions** isolates platform behaviour in minutes and costs
  pennies. Do it before optimizing image size or imports.
- **Measure cross-region transfer before assuming it's expensive.** Cloud Monitoring's
  `run.googleapis.com/container/network/received_bytes_count` (kind=google) gives bytes per job, and
  the Billing Catalog API gives exact SKU prices. `video-encoding-job` turned out to read only
  ~156 GB/month, about $1.60/month after GCS's 100 GB free inter-region tier, so it moved too
  (v0.249.1). Writes to GCS from Cloud Run are free. Also push the image to a same-region registry so
  the multi-GB image never crosses regions (Artifact Registry egress).
- **Keep region-for-jobs separate from `GCP_REGION`.** The workers still use `GCP_REGION` for other
  resources. Same lesson as `cloud_tasks_region` (job b8bda9c2).

## "Eager" prep keyed to the wrong pipeline stage silently became lazy (Sep 2026, v0.238.0)

**Symptom:** clicking the backing-vocals waveform in the preview modal played nothing for 7-15 s.
**Cause:** review OGGs are "eagerly" transcoded in `screens_worker` — but screens triggers on
*lyrics* completion, and audio separation usually finishes later. The stems didn't exist yet, so
their OGGs were only made on demand by the API (`Cache miss, transcoding …`) on the modal's first
fetch. A Firestore/GCS sweep found 29/38 in-review jobs affected — the "fallback" was the norm.
**Fix:** `audio_worker` transcodes the review stems (in parallel, forced — fresh stems supersede old
OGGs) right after uploading them; the review page also pre-warms the browser cache with the stem
URLs once the main review audio is ready.
**Lesson:** when prep work depends on artifacts from parallel stages, run it where the artifact is
*produced*, not at a milestone that merely usually comes after. To spot it: compare GCS object
timestamps (derived file created at user-open time vs. its source's creation time).

## Sync GCE calls on the API event loop froze every request — "Complete waits for the preview" (Sep 2026, v0.237.0)

Andrew reported that clicking **Complete** in the lyrics review before the preview video
loaded "waits until the preview loads before it submits". The frontend never gated on the
preview; prod logs (job e80caa57) showed the API instance's **event loop frozen** twice:
`POST /corrections` finished its handler work in 0.5 s but its response wasn't written for
13 s, and a trivial `GET /jobs` took 5 s in the same window. Investigation + numbers:
`docs/archive/2026-09-23-complete-skip-preview-wait-plan.md`.

- **A synchronous Compute API call inside an `async def` blocks the whole instance.**
  `EncodingWorkerManager.ensure_any_running/ensure_primary_running` do
  get + start + wait-for-operation (10–20 s for a stopped VM). Two async callers ran them
  inline: the preview encode's `_warmup_encoding_worker_fallback` (fires 2–6×/day from the
  API service) and `WorkerService._warmup_encoding_worker` (docstring said "fire-and-forget";
  it was neither). Fix: `await asyncio.to_thread(...)`, and for the trigger path a tracked
  background task so `/complete` returns without waiting. 62/142 completes over 14 days had
  taken > 3 s (max 35 s).
- **Cheap detector for a frozen loop in Cloud Run logs:** a handler's last log line lands
  many seconds before uvicorn's access-log line for the same request, and unrelated
  cheap endpoints on the same instance spike at the same moment.
- **Abandon work nobody can consume.** The background preview encode now watches the job's
  Firestore status (not an in-memory flag — the `/complete` request may hit another
  instance) and cancels itself once the job leaves review, so a discarded preview can no
  longer cold-start a fallback VM or keep polling the encoder.

## Cold start = imports + lifespan; fix heavy imports at the SOURCE module (Sep 2026, v0.235.0)

A fresh Cloud Run instance took ~16s to serve its first request: ~8–9s of Python
imports plus ~7.5s of lifespan preloads (spaCy/NLTK/Langfuse/credential checks)
that gated readiness — Cloud Run holds routed requests until lifespan startup
returns. Diagnose with `python -X importtime -c "import backend.main"` (rank
cumulative times, walk the tree) and prod-log gaps ("Starting …" → "Application
startup complete").

**Rules that came out of it:**
- Make heavy libraries lazy in the module that imports them (syllable_counter,
  phrase_analyzer, audio_processor…), not in each downstream importer — main.py
  imports ~20 route modules and ANY path to the heavy lib reinstates the cost.
  `backend/tests/test_cold_start_imports.py` guards the graph in a subprocess.
- Watch indirect drags: spacy pulls **torch** via thinc; secretmanager pulls the
  whole google.api_core/grpc graph (~1.7s); google-genai is ~0.6s per importer.
- PEP 562 module `__getattr__` preserves patchable module attributes
  (`audio_processor.Separator` etc.) for tests — but intra-module code can't use
  those names: LOAD_GLOBAL does NOT consult module `__getattr__`, so internal
  call sites must use helper functions (which check `globals()` first so test
  patches still win).
- Startup warmup that exists for *worker* code paths (NLP model preloads) goes in
  a daemon thread from lifespan, never inline before `yield` — and heavy first
  imports belong in that thread or in to_thread'd sync fns, never in an async
  handler (event-loop-blocking lesson from v0.230.0/v0.231.1).

## Server-Applied State Needs Its Own Undo Data, Not Just Client Undo State (Sep 2026)

The pre-apply feature (C2, PR #957) started baking AI lyric corrections into
`corrections_updated.json` server-side, before the review page ever loads, so the
review UI's `data` is already the corrected state on first render. But the per-item
Undo and "Revert all" controls in the auto-correct panel were built around
`undoInfos` — an in-memory map (`useAutoCorrect.ts`) only ever populated at the
moment the *browser* applied a suggestion. For pre-applied jobs nothing ever
populated it client-side, so both controls were silently hidden — Andrew reported
"the 6 auto-corrections applied section doesn't let me undo or revert any". The
"Undo All" header button looked similarly broken, but is actually a different,
correctly-behaving feature (resets in-session manual edits back to page-load state)
that has nothing to undo when the only "changes" are ones baked in before load.

**Fix / rule:** when a mutation moves from client-side to server-side, any UI
affordance that depended on client-side-only bookkeeping (undo stacks, dirty flags,
"can revert" state) needs that data to move too — hiding the affordance for the new
path is a silent feature regression, not a safe default. Here, `apply.py`'s
`apply_suggestion` now takes an optional `undo_out` dict and records enough to
reverse itself (removed words, new word ids, segment id) exactly like the frontend's
own `SuggestionUndoInfo`; `pre_apply.py` persists it in
`metadata.auto_approval.undo_info`, and `useAutoCorrect` seeds its undo map from
that on load. Jobs pre-applied *before* this fix shipped simply have no undo info —
same as a stale suggestion — so the buttons correctly stay hidden only for those.

---

## Update Firestore Job Maps with Dot-Path Fields, Never Read-Modify-Write (Aug 2026)

`JobManager.update_file_url` and `update_state_data` used to `get_job()`, copy the
whole `file_urls`/`state_data` map, set one key, and re-persist the entire map. The
audio and screens workers run **in parallel** and both write these maps, so a write
built from a stale snapshot silently dropped a sibling key set in between (a classic
lost update). Real symptom: a `backing_vocals.flac` stem uploaded to GCS but **missing
from `file_urls.stems`** → the instrumental-review UI couldn't load the backing preview,
and `_analyze_backing_vocals` early-returned ("0% backing detected"). Rare — needs a
precise interleaving (~1 in 4 parallel jobs).

**Fix / rule:** write a single Firestore dot-path field so the server merges siblings —
`update_job(job_id, {f"file_urls.{category}.{file_type}": url})`, exactly like
`update_processing_metadata` already did. Any code that does read-copy-mutate-write on a
nested job map is exposed to the same race. Keys must be plain identifiers (no dots), or
the path is misread as further nesting. Belt-and-suspenders: `_analyze_backing_vocals`
now recovers a stem that exists at the conventional GCS path but is unregistered, and
stores a fallback analysis instead of a silent early-return.

**Follow-up sweep (Sep 2026):** a codebase-wide audit found the same read-copy-mutate-write
pattern in 8 more sites, now converted to atomic dot-path writes: the video worker's three
distribution/redistribution writes (`video_worker.py`), the audio-editor undo/redo/apply/
upload endpoints (`review.py`), and the deferred YouTube-URL write (`youtube_queue_processor.py`).
The video-worker ones were the most dangerous — they `.pop('visibility_change_in_progress')`
and rewrote the whole map, so a stale write could **revert the `worker_generation`
supersession-fence `Increment`** or clobber the visibility flag (the
"visibility-recycle-dataloss" surface). Clearing a key now uses `DELETE_FIELD` in the same
dot-path write. When you add a new nested-map write, grep for `{'state_data':` / `{**job.state_data`
before shipping. (Correct reference pattern: `duration_reconciliation.py` copies state only
to *read*, and writes via `state_data.<key>`.)

---

## Measure Human Edits by RECONSTRUCTION, Not the edit_log (Aug 2026)

The lyrics-review `edit_log_*.json` (typed frontend ops) is **unreliable** as a
measure of what a human changed during review — do not calibrate the auto-approval
scorer/gates on edit-log counts:

- **Timing edits are never logged.** `timing_change` exists in the op-type union and
  the replay UI badges it, but no code path emits it — the TimelineEditor drag/resize
  and the synchronizer tap-to-sync handlers never call `addEditEntry`.
- **A null `state_data.last_edit_log_path` is ambiguous.** The log is POSTed only
  `if (editLog.entries.length > 0)` and best-effort (silent failure), so null means
  *either* zero edits, edits-not-instrumented, *or* submission-failed.
- It's an intent-log, not an outcome-diff, so any un-instrumented edit path vanishes.

**Reliable method:** reconstruct the post-AI/pre-human state and diff it against the
human's final. `apply.build_applied_segments(raw_corrections, suggestions)` gives the
post-AI segments; diff vs `corrections_updated.json` across **all three edit axes** —
measure everything, not just text:
- **TEXT** — `difflib` over word text (insert/delete/replace).
- **TIMING** — >20 ms start/end deltas on unchanged words (the axis edit_log is 100% blind
  to; e.g. Pendulum "The Other Side" = 45 timing edits, 0 text).
- **STRUCTURE** — line split/merge, via segment membership of untouched words (a flat
  word-stream diff misses these).

Suggestion source: `corrections_updated.metadata.auto_approval.suggestions` (pre_applied
jobs) or `auto_correct_cache/<hash>.json` (client-applied). The tool also has a
`best_effort` mode (bypasses production safety-aborts so vocalization-heavy jobs still
measure) and handles correction-disabled jobs (raw IS the post-AI state). Known limit: it
measures the human's **net** change vs the AI accept-all state — an edit that coincides
with a suggestion nets to 0. Tool + full write-up: workspace
`docs/automation-corpus/reconstruct_edits.py` + `reconstruction-remeasure-2026-08-30.md`.

**P8 phantom-parenthetical fixer (v0.212.0):** the re-measure showed deleting phantom
parentheticals ("(Instrumental break)", "(I'm sorry)", unanchored "(Angel baby)"
duplicates) is a recurring, cleanly-deterministic human edit. The decisive signal is
that **every word of the parenthetical run is a gap word** (no confident reference
match) — this correctly deletes the duplicate even when its tokens appear elsewhere in
the references. `deterministic.phantom_parenthetical_suggestions` emits the delete, and
`scorer._extract_gating_signals` now excludes words a WINNING delete suggestion removes,
so a phantom that will be auto-deleted no longer trips the phantom gate.

## Don't Invent Silent Fallbacks — Ask or Fail Loud (Jun 2026)

When the desired behaviour for an edge case is unclear, **do not** invent a quiet
fallback that lets the system keep going while doing the wrong thing. Either ask
the human, or fail loudly with a clear, specific error. Silent fallbacks hide
bugs: the system "works" while producing wrong output, and the real failure
surfaces much later (or never).

**Motivating incident (2026-06-08):** a Facebook-URL job failed with a generic
"Failed to download audio file". A non-YouTube path had silently fallen back to
running yt-dlp *inside the Cloud Run container* (flacfetch was supposed to be the
sole downloader), which then died in a broken `convert_to_wav`. The download had
actually succeeded — the fallback was both unintended and broken. The fix
**deleted** the fallback rather than patching it.

A full audit of the codebase's fallback paths followed — see
`docs/archive/2026-06-09-fallback-audit-plan.md` for the catalogue and the
per-item decisions.

**Rules of thumb:**
- A function that can't produce its result should **raise a specific exception**,
  not `return None` and let a caller surface a generic message. (See
  `download_audio()` in `backend/workers/audio_worker.py` / `lyrics_worker.py`:
  each failure mode now raises `DownloadError` with the real reason.)
- "If X isn't configured, silently do Y instead" is the most dangerous shape —
  especially around download, payment, job-state, and worker-triggering. Prefer
  failing closed and visibly. (See `YouTubeDownloadService.download` — no
  flacfetch → raises, no local yt-dlp.)
- Don't trust a comment that *says* a path is a safe fallback — verify what the
  user actually observes when it triggers.
- Comments/docstrings must not lie about fail-open vs fail-closed. The credit
  evaluation service is **fail-closed** (`pending_review` on error); its
  docstrings used to claim fail-open, which would have tempted a future
  maintainer to "fix" the code into a free-credit-abuse hole.
- A safe-but-silent fallback (e.g. empty `ADMIN_TOKENS` → everything 403s) should
  still log at ERROR so the error monitor alerts — a quiet warning reads as an
  auth bug, not a config error.

Good loud-failure models already in the tree to copy:
`lyrics_transcriber/output/video.py` (raises on a missing background image) and
`backend/services/visibility_change_service.py` (checks the trigger result,
restores state, and raises rather than silently dropping a worker trigger).

---

## Multi-instance-type encode pool: one shared speed-rank, availability-aware (Aug 2026, v0.195.0)

"c4d primary + a single n2 fallback family" is not resilient — a stockout is per
**(machine family × region)** and can exhaust every zone of a family at once. The
fix is a **ranked pool of ≥5 x86_64, 32-vCPU, ≥32 GB highcpu types across ≥3
independent silicon lineages** (c4d/c4/n4d + c2d/n2d/n2), tried fastest-first.

Three things that made this clean:
- **One pure preference module is the single source of truth.** Runtime selection
  (`encoding_service._build_worker_candidates` → `ensure_any_running`) and deploy
  green selection (`deploy_promote.select_green_candidates`) both call
  `backend/services/encoding_worker_preference.ordered_candidates`. Two call-sites
  computing "candidate order" independently WILL drift (they already had — runtime
  used secret order, deploy used "n2-first"). `deploy_promote` is loaded by path in
  CI, so it imports the module with a **by-path fallback** (an installed `backend`
  package can otherwise shadow the repo working tree).
- **Prefer fastest, but be availability-aware.** Base order is speed-rank (c4d
  stays top when it can start). A type that raises `ZONE_RESOURCE_POOL_EXHAUSTED`
  is recorded in Firestore `capacity_state` and **demoted for a 15-min cooldown,
  not dropped** — stops wasting ~2 min/attempt probing a known-dead type, then
  re-probes so we snap back to c4d the moment capacity returns.
- **Override routing must key off an explicit `is_primary` flag, not list
  position.** Once the ranker can put a fallback ahead of a stocked-out primary,
  "candidate index 0 == primary" is false and the active-override set/clear logic
  breaks silently (routes to the primary IP while a fallback is actually running).
- **Disk-type is family-specific:** next-gen Titanium families (c4/c4d/n4/n4d)
  support **hyperdisk-balanced only**; older families (c2d/n2/n2d) use
  **pd-balanced**. Wrong disk type = GCE rejects the instance at create.
- **Bake the full dep tree (CPU-only torch) into the image.** Each new fresh type
  VM otherwise hits the fragile first-render `ensure_latest_wheel` full-tree
  install; baking it (CPU torch via `--index-url` the PyTorch CPU index) makes all
  types boot self-sufficient. CPU torch avoids multi-GB CUDA wheels the encode path
  never uses. Verify `torch.version.cuda is None` — NOT `cuda.is_available()`,
  which is False on the GPU-less builder even for a CUDA build.

## Concurrent encodes OOM-killed the worker → lost renders (Aug 2026, v0.194.0)

Three renders submitted at once ran as **3 concurrent 4K ffmpeg encodes** on the
single 32 GB `n2-highcpu-32` fallback worker (both 60 GB c4d primaries were down
in a Spot stockout). Combined RSS ~30 GB tripped the kernel OOM-killer, which
killed ffmpeg and restarted the `encoding-worker` service, wiping its in-memory
`jobs` registry. Every client poll then got `404 not found` → `lost contact with
worker after 5 consecutive poll failures` → all three jobs failed.

**Root cause:** the worker used `ThreadPoolExecutor(max_workers=4)` — up to 4
heavy encodes in parallel. ffmpeg already saturates every core for one job, so
parallelism bought **no throughput**, only multiplied peak memory.

**Fix:**
- **Serialize the heavy lane.** Split into `heavy_executor`
  (`max_workers=ENCODING_HEAVY_CONCURRENCY`, default **1**) for renders/encodes
  and `light_executor` (previews + wheel installs). One heavy ffmpeg at a time =
  OOM-proof on any machine type; extras queue as `pending` (surfaced via
  `queue_position`). `backend/services/gce_encoding/main.py`.
- **Resubmit on a lost job.** `wait_for_completion` now raises
  `EncodingJobLostError` on a 404 *after the job was already seen* (a pinned poll
  can only 404 if the worker lost it) or a terminal failure carrying
  `restart_failure_code`. The render/encode workers wrap their submit+wait in
  `run_with_lost_job_resubmit`, which resubmits as a fresh `<id>_retry_<hex8>`
  (bounded). Backend must **re-raise** the typed error, not flatten it to
  `success=False` (`encoding_interface.py`).
- **Queue vs run timeout.** Time spent `pending` counts against a generous
  `queue_timeout`, not the per-run `timeout`, so a burst can wait in the queue
  and still succeed.

**Principles for next time:**
- CPU-bound work that already uses all cores should run **one at a time** per
  box; add throughput with more workers, not more per-worker threads.
- On a *pinned* poll, a `404` means the job is gone — treat "never existed"
  (before first success) and "vanished mid-run" (after) differently.
- A restart-recovery that persists jobs is not enough if the reload skips
  *terminal* states — the client-side lost detection is the real safety net.

---

## Naive `datetime.utcnow()` → wrong timezone in the UI (Aug 2026)

Job `created_at` and timeline/log timestamps were built from naive
`datetime.utcnow()` and serialized via `model_dump(mode='json')` /
`.isoformat()`, producing ISO strings with **no timezone offset**
(`"2026-08-14T18:10:25.123456"`). Firestore stored them as plain strings and
returned them verbatim. The frontend's `new Date(str)` parses an offset-less
ISO date-time as **local** time, so the raw UTC wall-clock was shown
unconverted — off by the viewer's UTC offset.

Two-part fix:
- **Display layer (`frontend/lib/utils.ts` → `parseServerDate`)**: treat
  offset-less ISO date-times as UTC (append `Z`). This corrects *all* existing
  data immediately, no migration. Use it for any backend timestamp before
  `new Date()`/`toLocaleString()`.
- **Write layer**: `datetime.now(timezone.utc)` so new strings carry `+00:00`.

Takeaways: (1) never serialize a naive datetime to the client — always
timezone-aware UTC; (2) fixing at the display layer beats a data migration when
old rows are already ambiguous; (3) datetime arithmetic must guard for both
naive and aware (`if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)`),
as `job_health_service` already did.

---

## Portrait (9:16) video: re-render, never transform the finished video (Jul 2026)

The karaoke video is `ffmpeg` compositing a background + audio + an `ass=` **subtitle
filter**, and the generated ASS bakes **absolute pixel coordinates at 3840×2160**
(`{\an8}{\pos(1920,Y)}` per line). That has a hard consequence for portrait output:
you cannot post-process the finished 16:9 video into a good 9:16 one — letterboxing
leaves the lyrics tiny in ~32% of the frame, and centre-cropping slices the start/end
off **every** line. The only good option is to **re-render at portrait resolution with
the lyrics re-wrapped** for the narrow frame.

This is cheap because the generator is already parameterized: `SubtitlesGenerator` /
`VideoGenerator` take a resolution tuple + font/line-height, and `SegmentResizer` wraps
lines via `max_line_length`. The portrait module (`karaoke_gen/portrait/`) drives them
directly at 1080×1920 from the same `corrections_updated.json` — so word-by-word timing
is identical to the landscape video; only layout changes. Gotchas found while building it:

- **Wrapping orphans:** `SegmentResizer` splits at natural breaks (commas), which in a
  narrow frame can strand a one-word line ("No,"). A small merge-back pass
  (`portrait/wrap.py`) fixes it without re-splitting (preserves per-word timing).
- **Sync without countdown:** use the **un-padded** instrumental + **un-countdown-processed**
  segments — they're inherently in sync (original transcription timing); the portrait
  title card provides the lead-in. Don't reuse the landscape's padded instrumental with
  un-shifted segments or they drift by the padding amount.
- **Fonts on the GCE encoder:** libass resolves the lyrics font via fontconfig (the render
  step registers the theme font on the VM), but the PIL-drawn header needs an actual
  **file** — resolve it with `fc-match --format=%{file} "<family>"`.
- **Integration is zero-plumbing on the distribution side:** the portrait file is written
  into the encoder's `output_dir`, so it rides the existing `finals/` GCS upload, and
  `_upload_to_dropbox` uploads the whole local output dir. Only the orchestrator's
  explicit **download allowlist** (`_download_gce_encoded_files`) needed a new mapping —
  YouTube/Drive use their own allowlists, which is exactly why the portrait file is
  naturally excluded from them.

Whole feature is additive + `PORTRAIT_RENDER_ENABLED`-gated + non-fatal: a portrait render
failure logs and returns `None`, never blocking the landscape outputs or distribution.

## Cloudflare edge in front of Cloud Run — the SSL "dragon" (Jul 2026)

Putting `api.nomadkaraoke.com` behind Cloudflare (WAF/rate-limit/origin-lock)
surfaced several non-obvious gotchas. See `infrastructure/modules/edge_security.py`
and `docs/archive/2026-07-20-edge-security-*.md`.

- **Cloud Run domain-mapping managed certs cannot provision behind Cloudflare.**
  Even with a correct grey-cloud CNAME → `ghs.googlehosted.com` (right DNS,
  propagated, no CAA), Google's ACME challenge is "not visible through the public
  internet" and the cert stays `pending` forever. Recreating the mapping doesn't
  help. **This does not matter** because the zone SSL mode is **"full" (not
  strict)**: Cloudflare encrypts to the origin but doesn't validate its cert, so
  the edge works regardless and is **renewal-safe** (a never-provisioning /
  never-renewing cert can't cause a 525 when the cert isn't checked). **Rule:
  keep the zone on "full", never "full (strict)".** The much-feared run.app
  SNI-override Origin Rule and a GCP load balancer are both unnecessary — and the
  Origin Rule is blocked anyway by the zone's singleton `http_request_origin`
  entrypoint (already holds a flacfetch prod rule).
- **A proxied (orange) record blocks cert issuance** (DNS points at Cloudflare,
  not `ghs`) — so if you ever DO need the managed cert, create grey → provision →
  flip orange. For the prod cutover this was moot: `api`'s cert already existed
  and "full" mode tolerates it, so the cutover was just the grey→orange flip.
- **Cloudflare Free-plan WAF/rate-limit constraints (fail at apply time):** the
  regex `matches` operator needs Business+ (use `contains`); rate-limit `period`
  must be `10`s and `characteristics` MUST include `cf.colo.id` (per-colo
  counting); managed OWASP ruleset is Pro+ only.
- **Origin lock without breaking internal callers:** all internal traffic (Cloud
  Tasks via `CLOUD_RUN_SERVICE_URL`, schedulers, frontend) reaches the backend
  through `api.nomadkaraoke.com`, so it traverses Cloudflare and carries the
  injected `X-Edge-Auth` header. Validated by running the prod E2E in `warn` mode
  first and confirming **zero** missing-header warnings before flipping to
  `enforce`. Health/root paths are exempt (Cloud Run probes hit the origin
  directly).
- **Applying from a worktree:** the prod Pulumi stack shows benign cross-worktree
  Cloud Function source-archive drift (last applied from a different worktree) —
  apply edge changes with `pulumi up --target <urn>` to avoid touching it. CI
  does NOT auto-run `pulumi up` (apply locally before merge).

## Magic-link auth vs. email link-scanners (Jul 2026)

- **Never auto-consume a single-use token on page render.** `/auth/verify` used to
  call `verifyMagicLink(token)` from a `useEffect` on mount (no user gesture) against
  the state-mutating `GET /api/users/auth/verify`. Any agent that renders the page and
  runs its JS — Gmail/Safe-Browsing scanners, corporate security proxies — burns the
  token and creates a throwaway session, so the real user then sees "This link has
  already been used." Diagnosed for one user whose links were consumed within ~60s by
  Google LLC IPs (`2607:f8b0…`), his own click losing a sub-second race in Cloud Run logs.
- **Fix pattern:** gate verification behind an explicit "Complete Sign-In" click
  (`frontend/app/[locale]/auth/verify/page.tsx`). Scanners render but don't click, so
  the token survives. Switching GET→POST alone does NOT help — a JS-executing scanner
  runs the fetch regardless of method; the user-gesture gate is the robust mitigation.
- **Still latent:** the admin one-click login path (`/app?admin_token=…`,
  `frontend/app/[locale]/app/page.tsx`) auto-verifies the same way. Admin-only/low-volume,
  so not yet gated — apply the same pattern if it ever bites.

## Bulk Mode (Jun 2026)

- **Auto-pick "tier 1" rule is duplicated** between `frontend/lib/audio-search-utils.ts`
  (`getSearchConfidence`) and `backend/services/audio_search_service.py`
  (`pick_auto_selection`). The backend port drives the `bulk_search_worker`
  auto-select decision. If you change the rule, change BOTH — the parity is guarded
  by `backend/tests/test_bulk_foundations.py`. The seeder bar for BEST CHOICE is the
  `BEST_CHOICE_MIN_SEEDERS` constant on both sides (10 since Oct 2026; it was 50, which
  parked well-matched lossless album torrents with 15-31 seeders for manual choice). A
  test asserts the two values match. The bar also applies to unattended KaraokeHunt
  conversions (`karaokehunt_conversion.py` calls `pick_auto_selection`), where the
  title/filename check is the guard against wrong picks.
- **Album batches search the album once (Oct 2026).** Searching each track separately made 12
  searches for a 12-track album. flacfetch runs searches on ONE worker
  (`flacfetch/api/routes/search.py` `_search_executor`), so 4 concurrent requests just queued
  there and the queued ones ran out their 95s budget (4/12 failed). A title-only file search
  also missed the album for a common title ("Time"). Now `bulk_search_worker` sends one
  flacfetch `/search/album` per album (`backend/services/bulk_album_search.py`) and runs any
  per-track fallback with `SEARCH_CONCURRENCY = 1`. Don't raise that without raising
  flacfetch's executor.
- **Auto-pick checks the artist on the backend too** (`is_artist_match`, port of the frontend
  `isArtistMatch`, but Unicode-aware so CJK/Cyrillic names and "&"/"and" compare), so a
  10+-seeder cover or tribute torrent isn't auto-picked. Side effect: "Various Artists"
  compilation results no longer auto-pick on the per-track and KaraokeHunt paths; they park.
- **Artist search must fold accents on BOTH sides (Oct 2026).** decide's `name_normalized`
  maps every char outside `[a-z0-9 ]` to a space, so "Maxïmo Park" is stored as `max mo park`
  and "maximo park" never matched; ~179k artists (Cyrillic, CJK, …) normalize to `""` and
  were unfindable. `search_artists` now applies `SEARCH_KEY_SQL` (NFKD, drop marks, fold
  ø/ß/æ…, keep letters of any script) to the name, every `musicbrainz.artist_alias`, and the
  query, in BigQuery. Don't search `name_normalized` for user-typed names. decide's
  `/api/catalog/artists` has the same flaw ("bjork" doesn't find Björk).
- **Bulk batches have a search deadline** (`BATCH_SEARCH_DEADLINE_SECONDS`, 3000s): with one
  search at a time a 100-song text batch could outlast the 3600s Cloud Run Job, so jobs
  still waiting at the deadline are parked for a manual pick instead of stranded.
- **Album cover thumbnails** in the By-album picker load straight from the Cover Art
  Archive in the browser (`coverartarchive.org/release-group/{mbid}/front-250`), with the
  disc icon as fallback when there's no cover. This isn't the live MusicBrainz API, and no
  request goes through our backend.
- **The duration-delta charge is replicated** in `bulk_search_worker._auto_select`
  using the same primitives/state keys (`credits_charged`/`select_charge_applied`)
  as `audio_search.select_audio_source`, rather than refactoring the proven money
  path. Keep them in sync.
- **KaraokeNerds availability** reuses the existing `karaokenerds_service`
  scraper via `check_community_versions_batch` (it has the `is_community` flag,
  matching "community-*created* version"). We deliberately did NOT add a
  karaoke-decide BigQuery endpoint — its catalog is search-based and lacks the
  community distinction.
- **Parked bulk jobs are hidden from the main jobs list** (the dashboard filters
  out `awaiting_audio_selection`). The bulk review queue renders them itself, and
  the batch_id is persisted to `localStorage` so a returning user can finish them.

## AI Generation Patterns

### Auto-Correction Take 3: Suggestion Layer, Not Silent Application (Jun 2026)
Lyrics auto-correction failed twice (rule handlers, per-gap agentic LLM) and was fully disabled in PR #321 because it "created more work than it saved". The failures were architectural, not fundamental: per-gap calls with tiny context (10-30s × up to 74 gaps, blocking the pipeline) and silent application (every wrong fix = invisible reviewer work). The 2026 redesign inverts all three properties: **one whole-song call** (a full song + 3 reference sources ≈ 3K tokens), **on-demand from the review UI** (zero pipeline impact, failure = "no suggestions" never a stuck job), and **a pending-suggestion layer** the reviewer accepts/rejects per change (wrong suggestion = one click, and the EditLog `ai_suggestion_*` entries measure real accept rates for free). Eval before building: 30 real jobs with corrections.json (pre-review) + corrections_updated.json (human ground truth) made a 5-model benchmark trivial — and showed GPT-5.2 would have *worsened* lyrics (accept-all gap-closed −0.80) while Fable 5/Gemini 3.1 Pro close ~half the human-edit gap. Without that eval we might have shipped on the wrong model. Harness: `lyrics-alignment-eval-dataset/auto-correct-eval/`.

### Eval Metric Gotcha: Relative Metrics Explode on Near-Perfect Inputs (Jun 2026)
"Gap closed" (how much of the pre→ground-truth distance accept-all closes) goes violently negative on near-perfect transcriptions: one human edit in 198 words means 1−sim_before ≈ 0.003, so two harmless style suggestions read as −300%. Inspect the *suggestions themselves* before concluding a model is unsafe — in our case they were reference-supported tweaks (`all right`→`alright`) a human just didn't bother making. Report medians alongside means, and treat strict-precision as a floor, not the expected accept rate.

### Validate-and-Repair Loop with Plateau Detection (May 2026)
When chaining LLM calls into a repair loop (e.g. syllable-aware custom lyrics), score plateau detection on the **full score tuple** (`(violation_count, total_min_delta)`), not just count. A loop that compares `new_violation_count >= prev_violation_count` will trip on iteration 0 because there's no prior count to compare against — and even past the first iteration, you can lose deltas (fewer overshoot, but still N violations) without count moving. Using the tuple lets the loop detect "still improving" cases that pure count misses. Spec'd plan pseudocode often gets this wrong; verify against tests like `test_max_iters_reached`.

### Eval Harness Without Burning Budget — Disk-Backed Cache (May 2026)
For LLM eval harnesses where each fixture × settings combo costs a real API call: build an `LlmCallCache` keyed on `sha256(system_prompt + user_prompt + model + sorted_settings)` that writes responses to JSON on disk. Add a `replay_only=True` mode that raises on cache miss. This decouples deterministic re-scoring (cheap, replay-only) from baseline capture (expensive, with-cache). The eval runner monkey-patches `service._call_gemini` via `unittest.mock.patch.object` to inject the cache layer without touching production code paths. Pattern lives in `backend/eval/custom_lyrics/`.

### Shipping Without Phase 8 Validation — Deferred Falsifiability (May 2026)
The syllable-aware custom-lyrics feature was shipped with the eval harness fully built but **without running the v1-ships criteria checks** (Year 5 ≥75% pass@2, macro corpus ≥70% pass@2). User chose to test in prod rather than burn an afternoon on baseline capture. Risk-acknowledged trade: if real-world Gemini output doesn't hit the criteria, fallback paths in the spec (chunked generation, per-line repair) become post-ship work. The eval infrastructure is ready to run anytime — `make eval-custom-lyrics` against existing fixtures captures baselines on demand.

---

## UX Patterns

### Don't Conflate "No Results" with "Not Yet Searched" (Mar 2026)
When a search component initializes `results = []`, any rendering condition like `results.length === 0 && !error` will match both "search returned empty" and "haven't searched yet" (or "search failed silently"). Use an explicit state machine with phases (`searching | succeeded | failed`) so that "no results" UI only appears after a confirmed successful search. This prevents misleading users when the real problem was a timeout, network error, or silent exception.

### Fixture-Driven UI Verification
For UI that renders differently based on data (e.g., audio search result tiers), fetch real production data as fixtures and build a Playwright review tool. The `npm run fixtures:review-ui` pattern (41 fixtures, console-based `next()` advancement) was far more effective than manual testing or screenshots — caught edge cases with non-Latin filenames, single-character filenames, and underscore-separated names that unit tests alone would have missed.

### Filename Matching Normalization
When comparing filenames to search titles, treat underscores/hyphens/dots as word separators BEFORE stripping non-alphanumeric chars. Also require a minimum substring length (3 chars) to prevent false matches like filename "K" matching title "KoREH". For non-Latin scripts (Hebrew, etc.), return an indeterminate result rather than a false match or false mismatch.

### Song Suggestions: Don't Block Input, Enhance Later (Mar 2026)
Autocomplete on the artist/title input fields confused users — it wasn't clear why they should wait for results or what selecting one would do. Better approach: let users type freely on Step 1, then show catalog suggestions **in parallel with the audio search** on Step 2 (while they're already waiting). This way suggestions feel like a helpful enhancement rather than an obstacle. Two modes work well: (1) exact match → green "Song found" panel for formatting correction, (2) no match + poor audio results → amber "Did you mean?" fuzzy correction banner.

### Fuzzy Search: Artist Tiebreaker for Title-Based Fallback (Mar 2026)
When fuzzy-matching by title returns multiple artists with the same song name (e.g. "Bruises" by Lewis Capaldi vs Fox Stevenson), use the user's garbled artist input as a tiebreaker — `stringSimilarity(userInput, track.artist_name) * 0.2` as a bonus score. Also: Spotify's `q` parameter searches track names, not artist names, so `searchCatalogTracks(artist, artist, 20)` (artist as both query and filter) returns nothing. Use `searchCatalogTracks(artist, undefined, 20)` to get the artist's tracks via general search.

### Pipeline Robustness Patterns (Mar 2026)
Three patterns from investigating production job failures where errors cascaded far from their root cause:
1. **Validate every stage's outputs, not just some** — stage 1 of audio separation had validation for expected stems, stage 2 didn't. The missing validation let a transient Modal API failure propagate through 3 more functions before crashing with a confusing NoneType error.
2. **Block impossible downstream work early** — AudioShake returning 0 lyrics segments was treated as "success", letting the user submit an empty review that only failed at CDG generation. Validate at the boundary: if transcription returns 0 segments, fail with a user-friendly error, not 4 steps later.
3. **File handles in retry loops** — when wrapping HTTP calls with retry (e.g. tenacity), ensure file handles are re-opened on each attempt. A `with open()` wrapping a retried `requests.post(files=...)` exhausts the file handle on the first attempt; subsequent retries send empty data.
4. **Text normalization changes word counts** — `clean_text()` (strip punctuation, normalize whitespace) then `split()` can produce a different word count than the original Word objects list. In anchor sequence correction, `ref_texts_clean` had 599 words for Spotify but `ref_words` only had 528 Word objects. Anchor positions computed against the cleaned list were used to index the Word list, causing IndexError. Always bounds-check when indexing a different data structure than the one used to compute positions.

---

## Infrastructure

### GCE Metadata Writes Must Be Awaited (Mar 2026)
`compute_v1.InstancesClient.set_metadata()` returns an Operation object. Without calling `.result()`, the write completes asynchronously and fingerprint conflicts from concurrent calls are swallowed silently. This caused the runner manager's `last-activity` metadata to never persist, preventing idle shutdown entirely. Always await metadata operations.

### "Set Now and Keep" Anti-Pattern (Mar 2026)
When a metadata key is missing, don't set it to "now" and skip the action — this creates an infinite loop where the key never appears old enough to trigger the action. Instead, fall back to `creationTimestamp` (always available on GCE instances) as the baseline for idle time calculation.

### Encoding Worker Blue-Green: Named VMs Beat MIG for Small Scale (Mar 2026)

**Why not a Managed Instance Group?** MIG rolling updates don't support deep health checks — you can verify HTTP liveness but not "did a real encode actually work?". PR #587 showed that the service can respond to `/health` while failing all encode jobs (pip resolution error had broken the wheel). A real encode test catches this; a simple HTTP check does not. At two VMs, the operational complexity of a MIG (instance template management, rolling update policies, drain configuration) adds no value over two named VMs with a Firestore pointer.

**Still true after the multi-type pool (Aug 2026, v0.195.0).** Broadening to a 6-type fallback pool (see the v0.195.0 lesson above) is a stockout-resilience play and stays on the named-VM model: static IPs, IP-addressed blue-green, on-demand start/stop, deep encode-test-before-swap. A regional MIG with instance flexibility is GCP's textbook answer to stockouts, but it would replace IP addressing with service discovery / an internal LB and turn blue-green into rolling recreate — high blast radius for a system just hardened. **Revisit MIG only when we need horizontal autoscaling (>1 concurrent worker per burst) or VM sprawl becomes unmanageable (>~10 types).**

**Deep health check pattern**: After deploying to the secondary VM, CI runs a real encode job end-to-end before swapping traffic. This has caught broken deploys that passed all unit tests and liveness probes.

**JIT startup**: Tying VM startup to a user workflow event (entering the lyrics review page) gives ~60 seconds of natural warmup time before encoding is actually needed. Users are reading and editing lyrics while the VM starts — they never experience a cold-start stall. This avoids both 24/7 costs (~$400/mo) and noticeable latency.

**Idle shutdown must be external**: A Cloud Function watcher is more reliable than self-shutdown. If the encoding worker code has a bug that prevents it from shutting itself down, the Cloud Function still stops it based on Firestore activity timestamps. Self-shutdown approaches that rely on the worker's own health are circular — a sick worker may not be able to stop itself.

### Pending Jobs Guard Must Not Reset Idle Timestamps (Mar 2026)
When pending CI jobs are detected, keep runners alive but don't refresh their `last-activity` timestamps. Refreshing timestamps resets the idle timer, so runners can never accumulate enough idle time to be stopped — even after all jobs complete.

### "Is It Busy?" Guards Must Fail SAFE, Not Fail Open (Jun 2026)
Both stop paths for the GCE encoder VMs guarded against killing a busy worker by checking `/health`'s `active_jobs` — but both defaulted to **0 (= idle)** when `/health` was unreachable or slow (CI drain: `... || echo "0"`; idle Cloud Function: `except: return 0`). A busy encoder runs a 4K ffmpeg on all 32 cores and shares uvicorn with the encode subprocess, so `/health` can miss its timeout *while the VM is hard at work*. Combined with blue/green deploy churn (every merge cycles the VMs) and the 5-min idle check, this stopped VMs **mid-render**, orphaning the in-memory job so backend polls got 404 → "lost contact with worker ... not found" (incident 2026-06-15; the burst was self-inflicted by rapid PR merges during the tenant E2E, 0 in the prior 48h). **Rule:** a guard that decides whether to destroy work must treat "couldn't confirm" as "assume busy / don't act," never as the permissive default. Retry the probe, and only act on a *confirmed* safe signal (here: a real `active_jobs == 0` from a 200 response), with a bounded timeout so a wedged worker can't block forever.

### In-Flight Status Polls Must Be Pinned to the Worker, Not the Floating Primary (Jun 2026)

The day after the drain fix above, the **same** "lost contact ... not found" error recurred (incident 2026-06-16, job d3af33ae) — but this time the VM was *never* stopped mid-render. `EncodingService.get_job_status()` re-resolved the worker URL on **every poll** via `_get_worker_url()` → `config.active_url`. A blue-green deploy swapped the Firestore `primary_vm` pointer at 04:33:46 (worker-a → worker-b); 7s later the in-flight render's polls started hitting worker-b, which had never received the job → 404 → 5 failures → render failed. Worker-a was alive and finished the encode the whole time; nobody was listening. The drain (which keeps the old VM *alive*) can't help — the job is orphaned at the **poll layer** the instant the pointer swaps, 47s before any VM stop. **Rule:** once a job is accepted by a specific worker, every subsequent poll for that job must target *that* worker until terminal — the poll follows the job, not the floating primary pointer. URL re-resolution is correct for *capacity fallback* (dead primary → start fallback → re-route a fresh submission) but wrong for an *in-flight poll* (a different/fresh VM can't have the job; re-routing only yields 404). Fix: capture the worker URL **after** submit (reflects a fallback re-route, precedes any later swap) and pass it as `worker_url=` through `wait_for_completion` → `get_job_status`, which then pins the request and sets `allow_failover=False`. v0.184.2.

### Cloud Run GPU: Let the Platform Scale, Not Your Code (Mar 2026)

**Don't use fire-and-forget + semaphore on Cloud Run.** We tried making the `/separate` endpoint return immediately (fire-and-forget background thread) with a `threading.Semaphore(1)` to serialize GPU work. Cloud Run couldn't see background threads as "busy", so it routed ALL requests to one instance where they queued behind the semaphore — causing 30-minute timeouts in production.

**Fix: synchronous endpoint + `concurrency=1`.** Keep the HTTP request active during processing. Cloud Run sees the request as occupying the instance and scales to new GPU instances for concurrent jobs. This matches Modal's `.spawn()` pattern where each job gets its own container. The client POST timeout must match Cloud Run's request timeout (1800s).

**Rule of thumb**: If you need the platform's autoscaler to work for you, the request must stay active. Background threads are invisible to the platform.

### Direct GPU in Cloud Run Jobs > HTTP Microservice

When a Cloud Run Job needs GPU processing, attach the GPU directly to the Job instead of calling a separate GPU service over HTTP. Benefits:
- No HTTP timeout concerns (Jobs can run up to 24h)
- No connection management, retry logic, or polling
- Simpler architecture (1 hop instead of 3)
- Platform handles scaling naturally (each Job execution gets its own GPU)

The audio separator started as a separate Cloud Run Service called via HTTP from the audio worker Job. This required 1800s HTTP timeouts, complex retry logic, and caused a production outage when the fire-and-forget pattern interacted badly with Cloud Run's autoscaler. Moving the GPU work directly into the Job eliminated all of this complexity.

### GPU Docker Images: Pin CUDA-Specific Package Versions (Mar 2026)

**`pip install audio-separator[gpu]` pulls the latest PyTorch, which may require a newer CUDA than your runtime provides.** Cloud Run L4 GPUs have NVIDIA driver 570 (CUDA 12.8 max), but the default torch install gets `cu130` (requires CUDA 13.0), which fails silently — PyTorch reports "NVIDIA driver is too old" and falls back to CPU, then ONNX models fail to load.

**Fix:** Pin torch to a CUDA version your driver supports (`torch==2.6.0+cu126` from `--index-url https://download.pytorch.org/whl/cu126`), install it BEFORE `audio-separator[gpu]`, and protect it from being overwritten by later `pip install` commands (use `--no-deps` in the app layer).

**Validate with the actual Docker image, not just packages.** We proved the package combo worked interactively on a VM but missed that the app Dockerfile's `pip install -e .` (with `torch>=2.7` in pyproject.toml) upgraded torch back to cu130. The fastest debugging loop: spin up a GCE L4 VM (~$1/hr), build the Docker image locally, run separation inside the container with `--gpus all`, tear down.

### audio-separator Ensemble Presets Require Explicit load_model() (Mar 2026)

**Always call `separator.load_model()` before `separator.separate()`, even when using ensemble presets.** The Separator constructor with `ensemble_preset=` resolves the preset to model names but does NOT load them into memory. Calling `separate()` without `load_model()` fails with "Initialization failed or model not loaded."

Similarly, **baking models into Docker images requires downloading each model individually** — `Separator(ensemble_preset=...).load_model()` with no args doesn't trigger downloads. Use `sep.load_model(model_filename)` for each model file in the preset.

### Cloud Run Job Workers Must Be Idempotent on Retry-Triggered State (May 2026)

Cloud Run Jobs with `max_retries > 0` retry failed task attempts automatically (~75s delay). If a user clicks Retry in the UI during that window, the API spins up a *second* execution that races the first one's auto-retry. Both write to the same job state and trigger duplicate downstream workers (we saw double L4 GPU separation runs on job 8a9c74ff).

Defenses applied to `audio-download-job` and reusable elsewhere:
- **Worker idempotency**: short-circuit (return success) when the job's status is already past the worker's responsibility — don't re-do the work. The "fall through if download params exist" guard is the trap; it produces silent duplicate work.
- **Retry-pending marker**: when the worker fails and `CLOUD_RUN_TASK_ATTEMPT < max_retries`, write `state_data.cloud_run_retry_pending = { expires_at }`. The `/retry` endpoint refuses (409) while this is active, and the UI shows "Retrying automatically..." instead of a Retry button. Clear the marker on success.
- **Error message hygiene**: clear `error_message`/`error_details` on successful recovery so the dashboard doesn't display resolved transient failures on completed jobs.

`Job.status` is deserialised as a plain `str` (Pydantic `use_enum_values=True`), but worker code typically uses the `JobStatus` enum. Mixing the two in f-strings produces confusing messages like `downloading -> JobStatus.DOWNLOADING`. Always normalise to `.value` in user-facing messages.

---

## Architecture Decisions

### Separate Collections for Multi-App Projects
When multiple apps share a GCP project, use distinct Firestore collection names (e.g., `gen_users`, `decide_users`) from day one to avoid schema conflicts.

### LyricsTranscriber: Library, Not Server
Use LyricsTranscriber as a library (call `transcribe()`, `correct()`, save JSON to GCS), NOT the blocking `ReviewServer`. Skip `server.start()` entirely.

### Video Generation Timing
Lyrics worker saves JSON → Human reviews → Render worker generates video. Video must include human-corrected lyrics, so generation happens AFTER review.

### Parallel Processing
Audio separation and lyrics transcription run in parallel. Both can fail independently. Screens generation waits for both to complete.

### GCE Instance Selection for FFmpeg
AMD EPYC (C4D series) significantly outperforms Intel Xeon (C4 series) for CPU-bound FFmpeg encoding with libass. C4D-highcpu-32 is ~5x faster than C4-standard-8. C4D requires `hyperdisk-balanced` disk type.

### Data Types Must Enforce Their Own Invariants (Mar 2026)
When a data type has constraints on its fields (e.g., "word text must not contain newlines"), enforce them in the type's constructor (`__post_init__`), not in callers. This bug was caused by `Word` objects being constructed via two different code paths — one that stripped newlines (preview) and one that didn't (final render). The preview accidentally worked while final renders had corrupted subtitles with silently dropped lyrics. The fix: `Word.__post_init__` strips whitespace so ALL construction paths are safe, plus a defensive strip at the ASS output boundary.

**Key principles:**
- **Single source of truth for data invariants** — the type, not the caller, is responsible for field constraints
- **Defensive output boundaries** — even with clean inputs, validate at system boundaries (ASS file writing) as a safety net
- **Two code paths doing "the same thing" will diverge** — if preview and render both construct CorrectionResult, they must use the same method, not reimplementations

**Detection clue:** If `corrected.txt` shows correct lyrics but the video is missing words, check for embedded newlines in Word text corrupting ASS dialogue events.

### Large Documents: GCS + Firestore Metadata (Mar 2026)
When a document's payload can exceed Firestore's 1MB limit (e.g., CorrectionData at 100KB+ per session), store the payload in GCS and keep only metadata in Firestore. Use SHA-256 hash deduplication to avoid re-uploading identical data. For cross-document queries (e.g., searching sessions across jobs), use Firestore collection group queries on the metadata subcollection with Python-side text filtering — Firestore doesn't support LIKE/substring queries natively.

### Strip Whole Categories, Not Single Fields, From Firestore Saves (Jun 2026)
`submit_corrections` originally stripped only `reference_lyrics` before writing corrections to `state_data`. A 32-minute mashup (prod job 9a12cf0f, 422 segments) then hit the 1MB limit anyway — the real bulk was the segment arrays (`corrected_segments`/`original_segments`/`resized_segments`, ~600KB each), not reference_lyrics. **Lesson:** when guarding against the doc-size limit, persist a small *allowlisted summary* to Firestore (here: `{'corrected_segment_count': N}`) rather than denylisting known-big fields one at a time — the next big field will silently reappear. The full payload already lives in GCS (`corrections_updated.json`); the render worker reads from there. The only in-Firestore consumer was the complete-review 0-segment guard, which just needs the count.

### The Blocker Can Be a *Different* Field Than the One Being Written (Sep 2026)
A customer couldn't submit their review — `POST /jobs/{id}/corrections` failed with Firestore's "size (1,048,592 bytes) exceeds the maximum allowed size of 1,048,576 bytes". The corrections endpoint was innocent: it already persists only a tiny `{'corrected_segment_count': N}` summary (see above). The bloat was an unrelated field — a **1.19MB embedded `worker_logs` array** on the job doc. Once any field pushes a document to ~1MB, *every* subsequent write to that doc fails, so the symptom surfaces on whatever the user happens to click next. Two causes: (1) `worker_logs` is deprecated (logs now live in the `jobs/{id}/logs` subcollection) but the legacy dict-based `FirestoreService.append_worker_log` ignored `USE_LOG_SUBCOLLECTION` and kept appending to the embedded array — the review-flow `JobLogger`/`FirestoreJobLogHandler` in `job_logging.py` used exactly that path; (2) old docs already carrying the bloat can't be written at all. **Fixes:** route `append_worker_log` through the subcollection when the flag is on (stops new bloat), and make `update_job`/`update_job_status` self-heal — on a size-limit error, drop the deprecated `worker_logs` field and retry once (unblocks already-bloated docs on their next write, since ADC is read-only and can't be cleared out-of-band). **Lesson:** when a write fails on doc size, don't assume the payload you're writing is the culprit — measure per-field sizes (`len(json.dumps(v))`) of the *existing* document first.

### Scale Worker Timeouts by Input Size (Jun 2026)
The lyrics worker used a fixed 1200s transcription timeout. The same 32-min mashup flapped to `failed` when AudioShake was slow, even though a healthy run transcribes it in ~438s. Fix: `compute_transcription_timeout()` scales the safety-net timeout by ffprobe-measured audio duration, clamped to `[floor, cap]` where the cap stays under the Cloud Run Job task timeout (raised 1800→3000s; app cap 2700s via env). Fixed timeouts that work for the median input will fail outliers — scale by the dimension that drives the cost.

### Queue Instead of Skip for External API Limits (Mar 2026)
When an external API has a daily quota (e.g., YouTube Data API v3's 10,000 units/day), **never silently skip** the operation when the limit is reached. Instead: (1) Track actual quota units consumed, not just operation counts — a hard "10 uploads/day" limit was far too conservative when each upload costs ~300 of 10,000 available units, (2) Queue failed operations for automatic retry when quota resets — users expected YouTube uploads and got nothing, with no notification, (3) Send follow-up notifications when deferred operations complete. **GCP Cloud Monitoring as single source of truth**: Initially we self-tracked per-operation costs in Firestore, but the estimates drifted from reality (4,493 estimated vs 2,682 actual). GCP Cloud Monitoring's `serviceruntime.googleapis.com/quota/rate/net_usage` metric has only ~7 min delay — viable as the primary data source. Use a lightweight Firestore "pending buffer" for the delay window, with entries auto-expiring after 10 min. Sum raw per-minute datapoints (no aggregation) to match the GCP Console number. Use the external API's timezone for reset calculations (YouTube resets at midnight Pacific Time, not UTC).

### Deferred Job Creation with Search Sessions (Mar 2026)
When a multi-step wizard searches for resources before the user confirms (e.g., audio search in Step 2, job settings in Step 3), don't create the backend resource during the search step. Instead, store a short-lived session (Firestore TTL: 30 min) with the search results, and create the resource only at the final confirm step with all values set correctly. Benefits: no orphan records, no wrong-value patching, no ghost entries in lists, no spurious notifications. The session pattern works well: `search-standalone` returns `search_session_id` + results, `create-from-search` takes `search_session_id` + user choices → creates job with final values. Sessions auto-expire via Firestore TTL; no cleanup needed on back/abandon.

### Combined Review Flow (Jan 2026)
When two sequential human review steps can be combined into one, do it. We originally had separate steps: (1) lyrics review, (2) instrumental selection. This doubled user friction and email notifications. By the time users enter lyrics review, audio separation is already complete - the instrumental stems are ready. We combined both into a single "Combined Review" session: users review lyrics AND select instrumental track on the same page, submit once. **Benefits**: Better UX (one interaction vs two), faster turnaround, reduced drop-off, simpler email notifications, cleaner codebase. **Implementation pattern**: Move analysis that was done after review (backing vocals analysis) to before review (in screens_worker). Include instrumental options in the correction-data endpoint. Require instrumental selection in the review completion request body. Remove the separate `AWAITING_INSTRUMENTAL_SELECTION` state from normal flow (keep for edge cases like finalise-only jobs for DB compatibility).

---

## Common Gotchas

### Encoding Worker Capacity Resilience (May 2026)

**The 7 traps we hit, in order of discovery:**

1. **GCP `compute.instances.start` is fire-and-forget by default.** When the call returns, that doesn't mean the VM started — `ZONE_RESOURCE_POOL_EXHAUSTED` and `503 SERVICE_UNAVAILABLE` are returned in the operation result, not as exceptions. Always inspect `operation.error_code` after the call. Originally caused two real-user job failures with empty error messages because the readiness gate just timed out on a VM that had never started. Fix in `EncodingWorkerManager.start_vm` (PR #748).

2. **`f"...{e}"` produces empty string for bare `TimeoutError()`** (and any exception with no args). Users saw `"Video render failed: "` for 7+ minutes of retries. Always use `str(e) or repr(e)` as the fallback when surfacing exception messages to humans.

3. **`compute.instances.start` returns `503 SERVICE_UNAVAILABLE` for transient backend stress, not just capacity.** Initial fix only classified `ZONE_RESOURCE_POOL_EXHAUSTED` as transient/recoverable; `503` got the generic `EncodingWorkerStartError` and never triggered multi-zone fallback. Either treat the `EncodingWorkerStartError` parent class as fallback-worthy (what we did, PR #750) or expand the capacity error code list.

4. **GCE `c4d-highcpu-32` capacity in `us-central1-f` is unreliable enough to be useless as a fallback.** Provisioning failed there at create time on multiple attempts (the very thing the fallback is meant to mitigate). `-a` and `-b` were stable *at the time*. (PR #749) — **Superseded 2026-08-12:** see "Machine-family diversification" below; `-a`/`-b` are NOT immune — the whole `c4d-highcpu-32` family stocked out region-wide (a/b/c at once).

5. **`google-auth ≥ 2.40` uses mTLS-over-HTTPS for the GCE metadata server when `/run/google-mds-mtls/` certs exist on the VM.** Newer GCE images ship those certs; the mTLS handshake then fails with `SSL CERTIFICATE_VERIFY_FAILED` on freshly-provisioned VMs. The worker can't refresh its SA token, all GCS reads/writes break. Fix: set `GCE_METADATA_MTLS_MODE=none` in the systemd EnvironmentFile to force HTTP-on-port-80 metadata access. (PR #750)

6. **Composite Firestore index needed for `where(status) + order_by(updated_at)`.** Don't compose those server-side without the composite index. For small result sets just stream and sort in Python — matches the existing `recover-stuck-jobs` pattern. (PR #751)

7. **`_request_with_retry` captured the URL once before the retry loop.** When the warmup-fallback updated the active URL override (e.g., switching from a dead primary to a live fallback), the retry loop kept hitting the original (dead) URL for all 8 attempts. Fix: thread the relative `path` through and re-resolve `_get_worker_url() + path` on retries after warmup has fired. (PR #752)

### Machine-family diversification (August 2026)

> **Superseded by v0.195.0** — the "Multi-instance-type encode pool" lesson at the
> top of this file. The 2-family fallback fleet (c4d + n2) described below was
> broadened to a **ranked 6-family pool** (c4d/c4/n4d/c2d/n2d/n2), and runtime +
> deploy selection now route through the shared
> `backend/services/encoding_worker_preference.py` (fastest-first + 15-min capacity
> cooldown), not "primary first, fallbacks in declared order". The incident + root
> lesson below remain accurate history; the "Fix (Option B)" and "Architecture
> summary" specifics (2 families / 6 VMs / declared-order iteration) are outdated —
> see the v0.195.0 lesson for the current mechanism.

**Incident 2026-08-12:** `c4d-highcpu-32` hit a **region-wide `ZONE_RESOURCE_POOL_EXHAUSTED` stockout across `us-central1-a`, `-b` AND `-c` simultaneously.** Because the primary pair *and* both fallbacks were all the same machine family, every lane in `ensure_any_running` failed at once. Effects:
- **Preview** (`POST /api/review/{id}/preview-video`) fell through to slow local Cloud-Run encoding (~130–160 s), which **exceeds Cloudflare's ~100 s edge timeout** → browser got a **524 / "NetworkError when attempting to fetch resource"** even though the backend actually returned 200. The 524 and the NetworkError are the same event; backend logs showing 200 are misleading because the client was already disconnected.
- **Render** parked in `RENDER_PENDING_CAPACITY` and auto-retried (safe only if capacity returns within 24 h).

**Root lesson:** zone diversity is not enough — a stockout is per **(machine family × region)**, and it can take out *every* zone of a family in a region at once. The fallback fleet must diversify **machine family**, not just zone.

**Fix (Option B):** added `n2-highcpu-32` capacity fallbacks (`encoding-worker-fallback-n2c`/`-n2f` in `us-central1-c`/`-f`) — an independent, much deeper capacity pool. Runtime needed **no change** (`ensure_any_running` already iterates arbitrary `{vm,zone,ip}` candidates; `start_vm(zone=...)` is zone-generic); it's purely `infrastructure/config.py::EncodingWorkerConfig.FALLBACKS` (now carries per-VM `machine_type` + `disk_type`) + `encoding_worker_vm.py` + a new `encoding-worker-fallback-vms` secret version. Gotchas:
- **n2 does not support `hyperdisk-balanced`** → its fallbacks use `pd-balanced` boot disks (per-VM `disk_type`).
- **Keep the existing `-a`/`-b` entries byte-identical** (including the IP `description` string!) — changing even the Address description forces the Address to replace, which cascades to *replacing the c4d VM* (needs the very capacity that's out). Always `pulumi preview` and confirm the diff is purely additive (`+N to create`, no `+-replace` on existing encoding-worker VMs) before `pulumi up`.
- **Preview-timeout is a separate, still-open fragility:** a synchronous preval that outlives the ~100 s edge timeout gives users an opaque 524. Fast-follow options: make preview async/polling (like render), fail fast to local encode when all VM starts stock out, or raise the edge read-timeout for that route.

**Architecture summary (post-fixes):**
- 6 GCE encoding workers: 2 primaries in `us-central1-c` (blue-green, `c4d-highcpu-32`) + 2 `c4d` capacity fallbacks in `us-central1-a`/`-b` + 2 `n2-highcpu-32` fallbacks in `us-central1-c`/`-f`. All idle by default; started on demand.
- `EncodingWorkerCandidate` list iterated in `ensure_any_running` — primary first, fallbacks in declared order. Capacity errors fall through to next candidate; non-capacity start errors also fall through (broadened in PR #750).
- New `RENDER_PENDING_CAPACITY` job state for transient infra failures — different from `FAILED` (which is for unrecoverable bugs).
- Cloud Scheduler fires `/api/internal/retry-pending-render-jobs` every 10 min; 24h hard timeout per job.
- `EncodingWorkerConfig.active_url` returns the override URL when set, else primary. `_get_worker_url()` consults this with a 30s TTL cache.
- Both Cloud Run service AND Cloud Run Job (video-encoding-job) need `ENCODING_WORKER_FALLBACK_VMS` env — they each instantiate their own `EncodingService`.

**Files to know:**
- `backend/services/encoding_worker_manager.py` — multi-zone iteration, active-override mgmt
- `backend/services/encoding_errors.py` — typed exception hierarchy + capacity-error code set
- `backend/services/encoding_service.py::_request_with_retry` — URL re-resolve on retries
- `backend/services/encoding_service.py::_warmup_encoding_worker_fallback` — first-failure → start VM → invalidate URL cache
- `backend/workers/render_video_worker.py::_park_job_for_capacity_retry` — transition to `RENDER_PENDING_CAPACITY`
- `backend/api/routes/internal.py::retry_pending_render_jobs` — Cloud Scheduler entry point
- `infrastructure/encoding-worker/startup.sh` — `GCE_METADATA_MTLS_MODE=none` is set here
- `infrastructure/compute/encoding_worker_vm.py` — fallback VM IaC
- `docs/archive/2026-05-05-encoding-worker-capacity-resilience-plan.md` — original 3-phase plan

**See also:** TROUBLESHOOTING.md sections "Job stuck in `render_pending_capacity`", "Job failed: Video render failed: TimeoutError()", "Job stuck in `rendering_video` for hours".

### Firestore Timezone-Aware vs Naive Datetime Comparison (Apr 2026)
**What happened**: First instance — `_build_user_public()` compared `referral_discount_expires_at` (from Firestore, timezone-aware) with `datetime.utcnow()` (naive), causing `TypeError: can't compare offset-naive and offset-aware datetimes`. This crashed the `verify_magic_link` endpoint, **blocking ALL logins for referred users** in production.

Second instance — `record_earning()` in `referral_service.py` had the identical bug comparing `earning_expires` (derived from TZ-aware `referred_at`) against naive `datetime.utcnow()`. The exception was swallowed by a broad `except` in the Stripe webhook handler and only logged as a warning, so **every referral earning was silently lost** for ~3 weeks. `referral_earnings` collection was empty in production despite real referred-user purchases.

**Fix**: Check `expires.tzinfo` and apply it to `now` before comparing:
```python
now = datetime.utcnow()
if expires.tzinfo is not None:
    now = now.replace(tzinfo=expires.tzinfo)
has_discount = expires > now
```

**Pattern**: Always handle timezone-awareness when comparing Firestore datetimes with Python datetimes. Firestore returns `DatetimeWithNanoseconds` (timezone-aware). The codebase uses `datetime.utcnow()` (naive) everywhere. Any comparison between the two will crash.

**Test discipline**: Existing unit tests for `record_earning` mocked `referred_at` with naive `datetime.utcnow()`, so the bug was invisible to tests. When mocking Firestore-returned datetimes in tests, **always use TZ-aware values** (`datetime.now(timezone.utc)`) to match production reality. Broad `except Exception` blocks in webhook handlers must surface as ERROR-level logs (or alerts), not silent warnings.

### Firestore Composite Indexes Must Be Created for Multi-Field Queries (Apr 2026)
**What happened**: `get_dashboard_data()` queried `referral_earnings` with `.where("referrer_email", "==", ...).order_by("created_at", ...)` which requires a composite index. Without it, Firestore returns `FailedPrecondition: 400 The query requires an index`. This manifested as a 500 error on `/api/referrals/me` with CORS headers suppressed (frontend saw CORS error, not the real error).

**Fix**: Create indexes via `gcloud firestore indexes composite create`. Firestore error messages include a direct URL to create the needed index.

**Pattern**: Any Firestore query combining `.where()` + `.order_by()` on different fields needs a composite index. Create them proactively when adding new collection queries. Required indexes for the referral system:
- `referral_earnings`: (referrer_email ASC, created_at DESC), (referrer_email ASC, status ASC)
- `referral_payouts`: (referrer_email ASC, created_at DESC)

### Cloudflare Pages _redirects Can't Interpolate in Query Strings (Apr 2026)
**What happened**: Tried `/r/* /en/?ref=:splat 302` in Cloudflare Pages `_redirects` file. The `:splat` was passed literally as the string `:splat` instead of being replaced with the captured wildcard value. Multiple attempts with `:code`, `:splat`, and named params all failed.

**Fix**: Use a Cloudflare Worker (`worker.js` with `env.ASSETS.fetch()` fallback) for any redirect that needs to inject values into query parameters. Workers have full JS string manipulation.

**Pattern**: Cloudflare Pages `_redirects` `:splat` substitution only works in **path segments**, not in query strings, fragments, or other URL parts. For anything beyond simple path-to-path redirects, use a Worker.

### Next.js Static Export Cannot Serve Dynamic Routes on Cloudflare Pages (Apr 2026)
**What happened**: Created `/app/[locale]/r/[code]/page.tsx` for referral interstitials. Build failed: `Page "/[locale]/r/[code]" is missing "generateStaticParams()"`. Added `generateStaticParams` returning empty array — page existed at `/en/r/` but `/en/r/bevvy` still 404'd because no HTML file was generated for it.

**Fix**: Use a static page that reads dynamic values from **query parameters** instead of path segments. The interstitial page at `/en/r/page.tsx` reads `?code=bevvy` from `useSearchParams()`. The Cloudflare Worker redirects `/r/bevvy` → `/en/r?code=bevvy`.

**Pattern**: With `output: 'export'`, every URL must map to a pre-rendered HTML file. Truly dynamic paths (where you can't enumerate all values at build time) must use query params, hash fragments, or catch-all routes with known static paths.

### CI Deploy Cancellations Can Silently Skip Backend Deploys (Apr 2026)
**What happened**: PR #677 merged backend changes (referral attribution fix). The CI run was cancelled by a subsequent push, and the backend deploy job was skipped. The frontend deployed (from a later PR), but the backend was still running old code. Users couldn't get referral attribution because the backend fix never deployed.

**Fix**: After merging backend changes, verify the deploy job completed successfully — check for `completed (cancelled)` vs `completed (success)`. If cancelled, trigger a manual re-run or push a no-op commit.

**Pattern**: When multiple PRs merge in quick succession, earlier CI runs get cancelled. Frontend-only PRs won't trigger backend deploys. Always verify backend deploy status after merging backend changes.

### Gate Resource Recycling on Full Cleanup Confirmation (Feb 2026)
**What happened**: Brand code NOMAD-1271 was recycled and reused for a real song while old E2E test job files still existed in Google Drive, creating a duplicate in the public share.

**Root causes**:
1. `if gdrive_files:` skips cleanup when `gdrive_files = {}` (empty dict is falsy) — any falsy check on a collection will silently skip work
2. Brand code recycled after Dropbox cleanup success, *before* confirming GDrive was clean — partial cleanup allowed resource reuse with orphaned files

**Fix**: Use `if gdrive_files is not None` (or check explicitly). Gate resource recycling on **all** cleanup steps succeeding, not just the first one. When a resource has been distributed to N places, it's only safe to recycle when all N locations are confirmed clean.

**Pattern**: Treat resource IDs (brand codes, sequential IDs) like distributed transactions — either all distribution points are cleaned, or the ID stays reserved.

### Never Use JavaScript Getters in Zustand Stores (Mar 2026)
**What happened**: Tenant branding, features, and defaults always returned initial defaults instead of loaded tenant data. The Singa portal showed the Nomad Karaoke pink theme and default logo instead of Singa's green branding.

**Root cause**: The Zustand store defined computed values as JavaScript `get` property descriptors:
```typescript
// BROKEN - getter destroyed by Zustand's set() internals
const useStore = create((set, get) => ({
  tenant: null,
  get branding() { return get().tenant?.branding ?? DEFAULT_BRANDING },
}))
```
When Zustand calls `set()`, it uses `Object.assign({}, currentState, partialUpdate)`. `Object.assign` **invokes** getters and copies their return **values** as plain properties. After the first `set({ isLoading: true })`, `branding` became a frozen static copy of `DEFAULT_BRANDING` — all subsequent state updates were invisible to it.

**Fix**: Move computed values outside the store. Use standalone functions that compute from state on each access:
```typescript
function getBranding(state) { return state.tenant?.branding ?? DEFAULT_BRANDING }
export function useTenant() {
  const store = useTenantStore()
  return { ...store, branding: getBranding(store) }
}
```

**Pattern**: Never use `get` property descriptors in objects that will be spread or `Object.assign`'d. Zustand, Redux, and other state libraries that merge objects will silently destroy getters. Use wrapper functions or selector hooks instead.

### Conditional Returns Must Come After All Hooks (Mar 2026)
**What happened**: React Error #300 (hydration mismatch) in production on tenant portals. The error pointed to a hooks ordering violation.

**Root cause**: In `page.tsx`, a conditional early return (`if (isMounted && tenantInitialized && !isDefaultTenant) { return <TenantLandingPage /> }`) was placed between two `useEffect` hooks. When the condition was true, React saw fewer hooks than the initial render, violating the Rules of Hooks.

**Fix**: Move ALL conditional returns to AFTER the last hook call in the component. Add a comment: `// Must be AFTER all hooks to comply with React Rules of Hooks`.

**Pattern**: In Next.js static exports with client-side conditional rendering (e.g., `isMounted` guards), the conditional return is tempting to place early for readability. Don't. React requires the same hooks to execute in the same order on every render. Place conditional returns at the very end of the hooks section, never between hooks.

### Fail Fast, Don't Fall Back
Silent fallbacks hide configuration errors. When critical configuration is missing (themes, credentials, etc.), raise clear errors instead of falling back to defaults. Better to fail loudly during testing than silently produce incorrect output in production. Example: Theme validation (v0.109.0) now raises `ValueError` on incomplete themes instead of merging with defaults. This ensures all cloud jobs use complete, explicit themes with no silent degradation.

### Verify Active Worktree
Before making changes in a multi-worktree setup, verify which directory the user's dev server is running from.

### Theme-Aware Styling
Search for ALL non-theme-aware color patterns (`text-slate-*`, `bg-gray-*`) and fix in one pass. Use CSS variables like `text-muted-foreground`, `bg-card`, `border-border`.

### Backend Must Apply Defaults
When UI removes options, backend must apply sensible defaults. Don't rely on each endpoint to remember - centralize in core data layer.

### Centralize Job Creation Logic
When multiple code paths create jobs (file upload, audio search, webhooks), use a shared service for default resolution. The made-for-you webhook handler diverged from regular job creation, missing CDG/TXT defaults because it didn't call the shared `resolve_cdg_txt_defaults()` function. Fix: Create `job_defaults_service.py` with centralized helpers used by ALL job creation paths.

### Make State Transitions Loud, Not Silent (Feb 2026)
**What happened**: Jobs 06cfea29 and 984da08b got stuck at `pending` forever. The Made-For-You webhook handler triggered workers without first transitioning from PENDING to DOWNLOADING. The state machine returned `False` silently, workers ran, but job status never advanced.

**Root cause**: `transition_to_state()` returned `False` on invalid transitions, but callers didn't check the return value. Silent failures let bugs hide in production.

**Fix implemented**:
1. **Make failures loud**: `transition_to_state()` now raises `InvalidStateTransitionError` by default (use `raise_on_invalid=False` for soft failures)
2. **Centralize the pattern**: Created `start_job_processing()` helper that atomically transitions + triggers workers - all handlers use this instead of implementing independently
3. **Runtime consistency checks**: Added `job_health_service.py` with `check_job_consistency()` to detect stuck jobs (audio_complete but status=pending)
4. **Worker validation**: Workers now log warnings if triggered when job is in unexpected status

**Pattern**: When a function can fail, prefer exceptions over boolean returns. Silent failures accumulate into production bugs. Use centralized helpers for multi-step operations (state change + side effects) to prevent divergent implementations.

### Validate Pipeline Stage Outputs Before Proceeding (Feb 2026)
**What happened**: Jobs 5b6aba25 and 5161b069 completed with `enable_cdg=True` but no CDG ZIP was produced. The orchestrator silently caught a `FileNotFoundError` during CDG generation and proceeded to 11+ minutes of GPU encoding, distribution, and notifications — all for an incomplete output.

**Root cause**: CDG generation failed because `instrumental_selection: custom` had no case in the filename construction (fell through to "Backing" suffix). The `FileNotFoundError` was caught by a broad `except Exception` that just logged and continued, since "CDG is optional."

**Fix**: Add validation gates between pipeline stages. After packaging completes but before expensive encoding begins, verify that all enabled outputs were actually produced. If `enable_cdg=True` but no CDG ZIP exists, raise `RuntimeError` immediately. This fails fast, saves encoding costs, and makes the error visible.

**Pattern**: When a pipeline stage produces optional outputs that were explicitly requested, validate their existence before proceeding to the next stage. "Optional" means "can be disabled," not "can silently fail when enabled."

### Fix Both Sides of Dual Code Paths
When fixing a bug in a system with multiple code paths (e.g., legacy vs orchestrator, local vs cloud), verify ALL paths are fixed. PR #271 fixed the GCE worker to READ `instrumental_selection` but only checked the legacy path which was already SENDING it. The orchestrator path (production default) wasn't sending it. **Pattern**: If a component receives config from multiple callers, check ALL callers when fixing the receiving side. Write integration tests that cover each path.

### Test Real Code, Not Just Mocked Endpoints (Jan 2026)
**What happened**: Job `5a69afd1` failed in production with `ImportError: cannot import name 'run_video_worker' from 'backend.workers.video_worker'`. This function never existed - the import was incorrect from the start. The bug was introduced in commit 29be83cb (Jan 25, 2026) and reached production the same day.

**Why tests didn't catch it**: `test_internal_api.py` mocked the entire worker function, so the import statement inside the function was never executed:
```python
patch('backend.api.routes.internal.process_render_video', mock_render)
```
This verified the HTTP endpoint worked but bypassed all real worker code, including imports.

**The fix**: Added `test_render_video_worker_integration.py` with AST-based import validation that parses the worker source code and verifies every import actually exists. This test runs on every CI build and would have caught the bug before deployment.

**Pattern for preventing similar bugs**:
1. **Mock minimally**: Don't mock entire worker functions - mock only external dependencies (Firestore, GCS, APIs)
2. **Use AST validation**: For critical worker modules, add tests that parse the source and validate all imports exist
3. **Integration tests**: Use emulator-based integration tests (in `backend/tests/emulator/`) that execute real worker code paths

**Correct worker coordination pattern**:
```python
# ✅ CORRECT: Use WorkerService
from backend.services.worker_service import get_worker_service
worker_service = get_worker_service()
await worker_service.trigger_video_worker(job_id)

# ❌ WRONG: Import non-existent function directly
from backend.workers.video_worker import run_video_worker
await run_video_worker(job_id, job_manager, storage)
```

**Example 1:** The `gcs_path` parameter bug for remote flacfetch downloads was fixed for RED/OPS torrent sources in December 2025, but the same bug existed for YouTube sources. The fix only addressed one branch of the conditional, leaving YouTube downloads broken when remote was enabled. Always search for ALL code paths that might need the same fix.

**Example 2:** The countdown audio sync fix (PR #328) only fixed the writer side (`render_video_worker` updating `lyrics_metadata.has_countdown_padding`). The orchestrator path that READS that state and pads the instrumental wasn't updated. PR #338 added the reader-side fix: `OrchestratorConfig` now has `countdown_padding_seconds`, `create_orchestrator_config_from_job` reads from lyrics_metadata, and GCE worker pads instrumental audio. **Lesson**: When adding cross-worker state, trace the data flow end-to-end through ALL code paths (legacy KaraokeFinalise path AND orchestrator path).

**Example 3:** CDG sync fix (Feb 2026). Video rendering adds 3s countdown padding to audio AND shifts LRC timestamps by +3s. But CDG generation uses instrumental audio (no padding) while still using the countdown-shifted LRC timestamps, causing CDG lyrics to appear 3s late. **Root cause**: The LRC file was designed for countdown-padded video audio, but CDG uses unpadded instrumental. **Fix**: Pass `lrc_has_countdown_padding` flag to CDG generator, which strips the countdown segment and shifts timestamps back. **Pattern**: When one output format (video) transforms shared data (LRC), check if other consumers (CDG) need the original or transformed version.

### Worker Idempotency Must Complete the Lifecycle
When implementing idempotency checks that set `stage='running'` at start, workers MUST also set `stage='complete'` on success. Without the completion update, retries or reprocessing attempts will be blocked because the stage is permanently stuck at `'running'`. The fix in v0.108.14 added completion markers to render_video, video, and screens workers.

### pip Wheel Filename Validation (Feb 2026)
**What happened**: Job 749141f8 failed with "Cannot connect to host 136.119.50.148:8080" during encoding. Investigation revealed the GCE encoding worker service had crashed and was restarting. The crash was caused by pip rejecting `karaoke_gen-current.whl` with "Invalid wheel filename (wrong number of parts)".

**Root cause**: The `ensure_latest_wheel()` function in `backend/services/gce_encoding/main.py` downloaded all wheels from GCS using a wildcard pattern (`karaoke_gen-*.whl`), which included `karaoke_gen-current.whl`. This file is a convenience symlink/copy for CI deployment but lacks the version and platform tags required by PEP 427 wheel naming standard (`{distribution}-{version}-{python}-{abi}-{platform}.whl`). When pip tried to install it, it failed, causing the worker to crash.

**Why it was confusing**: The actual error ("Cannot connect") masked the real problem (wheel installation failure). The service was healthy but kept restarting due to the pip error, making it temporarily unavailable when Cloud Run tried to connect.

**Fix**: Filter out wheels containing '-current' before selecting which to install:
```python
wheels = glob.glob("/tmp/karaoke_gen-*.whl")
# Filter out karaoke_gen-current.whl (not a valid PEP 427 wheel name)
wheels = [w for w in wheels if '-current' not in w]
```

**Pattern**: When downloading artifacts with wildcards, filter results to exclude non-standard naming patterns before processing. CI convenience files (symlinks, "latest", "current") often don't follow the same naming conventions as versioned releases. Always validate artifact names match expected patterns before attempting to use them.

### Semantic Version Sorting (Feb 2026)
**What happened**: PR #384 fixed the invalid wheel filename crash but exposed a version sorting bug. Production encoder started showing "Encoder: v0.99.9" instead of the latest v0.116.1. The GCE encoding worker was running an extremely old version from months ago.

**Root cause**: After filtering out invalid wheels, the code used `sorted(wheels)[-1]` to select the "latest" wheel. This does **alphabetical sorting**, not semantic version sorting. String comparison puts "karaoke_gen-0.99.9-..." AFTER "karaoke_gen-0.116.1-..." because '9' > '1' in the second character position.

**Why it's tricky**: For some version ranges, alphabetical sorting happens to work correctly (0.100.0 > 0.99.0), but fails for others (0.99.9 > 0.116.1). This makes the bug intermittent and hard to notice until a specific version combination triggers it.

**Fix**: Extract version numbers from filenames and sort using `packaging.version.Version`:
```python
from packaging.version import Version
import re

def extract_version(wheel_path):
    """Extract version from wheel filename like karaoke_gen-0.116.1-py3-none-any.whl"""
    match = re.search(r'karaoke_gen-([0-9.]+)-', wheel_path)
    if match:
        return Version(match.group(1))
    return Version("0.0.0")  # Fallback for unparseable filenames

wheels.sort(key=extract_version, reverse=True)
latest_wheel = wheels[0]
```

**Pattern**: When selecting "latest" from a list of versioned artifacts (wheels, releases, tags), always use semantic version comparison, not string/alphabetical sorting. The `packaging` library is part of Python's standard packaging infrastructure and handles all semantic versioning edge cases (major.minor.patch, pre-releases, etc.). String sorting only works accidentally for some version ranges.

### Clear Worker Progress Keys When Reprocessing
When resetting a job or re-reviewing a completed job, all worker progress keys (`*_progress`) must be cleared from `state_data`. Workers check `state_data.{worker}_progress.stage == 'complete'` for idempotency - if stale keys exist from a previous run, workers will skip execution even though the job needs reprocessing. **Pattern**: Any operation that intends to re-run workers (admin reset, review resubmission) must explicitly clear progress keys using `job_manager.delete_state_data_keys()`. See `backend/api/routes/review.py:complete_review()` and `backend/api/routes/admin.py:clear_worker_state()`.

### Defense in Depth
Enforce critical requirements at multiple layers (e.g., reject at creation in JobManager + safety net at processing time).

### Retry Transient Failures (Feb 2026)
HTTP calls to services that can restart (VMs, containers) need retry logic with exponential backoff for connection errors.

**Implementation patterns:**
- Use exponential backoff with cap: 10s → 20s → 40s → 60s (capped)
- Retry on network errors (`httpx.RequestError`) and 5xx server errors
- Do NOT retry on 4xx client errors (bad request, auth failure, not found)
- Make retry configuration runtime-adjustable via environment variables
- Let exceptions bubble through retry logic before wrapping in custom error types
- Log each retry attempt with attempt number and wait time

**State persistence for retry capability:**
When operations can fail before completion, persist operation parameters BEFORE attempting the operation. This enables retry even if the operation fails. For example, when downloading audio, save the source info (provider, source_id, target_file, download_url) to the job document before calling the download service. If download fails, the retry endpoint can use these saved parameters to retry.

**Example (flacfetch client):**
```python
# Manual retry logic with exponential backoff
async def with_retry(func, *args, **kwargs):
    max_attempts = 9
    for attempt in range(1, max_attempts + 1):
        try:
            return await func(*args, **kwargs)
        except Exception as e:
            if not should_retry(e):  # Don't retry 4xx errors
                raise
            if attempt >= max_attempts:
                raise
            wait_time = min(10 * (2 ** (attempt - 1)), 60)
            await asyncio.sleep(wait_time)
    raise last_exception

# Wrap implementation, handle errors after retry logic
async def download_by_id(...):
    try:
        return await with_retry(self._download_by_id_impl, ...)
    except httpx.RequestError as e:
        raise FlacfetchServiceError(f"Download failed after retries: {e}")
```

See `backend/services/flacfetch_client.py` and `backend/tests/test_flacfetch_client.py` for full implementation.

### Cross-Domain localStorage
Auth tokens in localStorage are domain-isolated. Keep auth on a single domain or use cookies with `domain=.example.com`.

### Standalone HTML Pages Need Auth Fallback
Standalone HTML pages (like instrumental review) that use magic link tokens should also check localStorage for user auth tokens. Priority: full auth token (doesn't expire) > magic link token (expires). This prevents logged-in users from being blocked when their magic link expires.

### Local Mode Detection Must Check Routing Pattern
When detecting local CLI mode on localhost, check both port AND routing pattern. Hash-based routing (`#/{jobId}/route`) indicates cloud mode even on localhost:3000, while path-based routing (`/local/route`) indicates local CLI mode. This allows E2E tests to run in cloud mode on localhost without being misdetected as local CLI mode. **Implementation**: `isLocalMode()` should return false when it detects the hash-based routing pattern `#/?[^/]+/(review|instrumental)`, regardless of hostname/port.

### Tab Visibility Refresh
Use `visibilitychange` event for immediate refresh when user returns to tab, not just polling intervals.

### Pydantic Silent Failures
Setting a field that doesn't exist in a Pydantic model silently does nothing. Verify fields exist.

### Firestore Consistency
Update job, then verify update is visible before triggering workers to avoid reading stale data.

### Stale Object References
After calling async functions that update the database, re-fetch objects before making additional updates to avoid overwriting changes.

### Cross-Worker State Communication
When deferring processing from one worker to another, you MUST update the job state to communicate what was done. The countdown padding bug regressed multiple times because `render_video_worker` added countdown padding to vocals/audio but didn't update `lyrics_metadata.has_countdown_padding`, so `video_worker` didn't know to pad the instrumental, causing audio desync. **Pattern**: If Worker A performs an action that Worker B must know about, Worker A MUST write that info to `job.state_data` immediately after the action. Don't rely on implicit assumptions between workers.

**The flag has to be cleared too (2026-12-28, job 7eb2ae76).** `render_video_worker` only ever wrote `has_countdown_padding=True`. A job whose first render needed the 3s countdown was edited, the early lyrics were deleted, and the re-render needed no countdown. The flag from the first render stayed set, `video_worker` delayed the instrumental by 3s against an unpadded video, and the published final was 3s out of sync (the With Vocals video was fine, since it never uses the instrumental). `_record_countdown_padding` now writes the flag after every render, in both directions. **Pattern**: state that describes "what the last run did" must be rewritten by every run, not only set when the answer is yes.

### Google Drive Query Escaping
Escape special chars in Google Drive API queries: `'` → `\'`, `\` → `\\\\`.

### Google Drive Stale Connection on Cloud Run (Feb 2026)
**What happened**: Every GDrive upload silently failed for ~1 month (64 errors, 12+ jobs). Errors: `[Errno 32] Broken pipe` or `[SSL: UNEXPECTED_EOF_WHILE_READING]`. Jobs completed with `gdrive_files: {}` and no alert was sent.

**Root cause**: The singleton `GoogleDriveService` caches its HTTP connection. When Cloud Run containers sit idle between jobs, the underlying TCP connection goes stale. The next API call hits a dead socket. The orchestrator catches all exceptions in distribution and continues silently.

**Fix** (v0.119.7):
1. Added tenacity retry with `_reset_service()` (sets `self._service = None` to force fresh connection) on transient errors (`BrokenPipeError`, `ConnectionResetError`, `ssl.SSLError`)
2. Added `distribution_warnings` field to `OrchestratorResult` to track non-fatal upload failures
3. Added Pushbullet notification when distribution uploads fail, so operator is alerted immediately

**Pattern**: Any singleton service that caches HTTP connections should have retry logic with connection reset for stale connection errors. Cloud Run containers can idle for minutes between requests, killing keep-alive connections. Also, never silently swallow distribution failures - always track and alert on them.

### FFmpeg Path Escaping
For subprocess without shell, FFmpeg filter paths need: apostrophes escaped as `'\\''`, special chars as `\\[char]`.

### Unicode in HTTP Headers
Sanitize user input (artist/title) to ASCII for HTTP headers. Smart quotes, em dashes from copy/paste cause encoding errors. For CJK characters (Chinese, Japanese, Korean) that can't be replaced with ASCII equivalents, use RFC 5987 `filename*=UTF-8''` encoding in Content-Disposition headers instead of trying to force latin-1.

### CJK Characters in Title Cards (Mar 2026)
**What happened**: Job `f8a36b60` with Chinese artist/title rendered question marks on the title card, and download links failed with `'latin-1' codec can't encode characters`.

**Root cause (title card)**: The title screen uses `Montserrat-Bold.ttf` which has no CJK glyphs. PIL renders missing glyphs as question marks. The karaoke subtitle renderer already uses Noto Sans (with `fonts-noto-cjk` installed in Docker), but the title card `VideoGenerator` had no font fallback.

**Root cause (downloads)**: `sanitize_filename()` correctly preserves CJK characters (they're valid in filenames), but the `Content-Disposition` header used simple `filename="..."` which requires latin-1 encoding. CJK characters can't be encoded in latin-1.

**Fix**: (1) Added CJK font fallback in `VideoGenerator._render_all_text()` - detects CJK characters per text element and uses system Noto Sans CJK font via `fontconfig` (`fc-match`). (2) Added RFC 5987 encoding for Content-Disposition headers when filename contains non-latin-1 characters.

**Pattern**: When rendering text with PIL, the configured font may not support all scripts. Check if text contains characters outside the font's coverage and fall back to a system font with broader Unicode support (Noto Sans CJK). For HTTP headers, always handle the case where filenames contain characters beyond latin-1.

### Unicode in File Paths (Feb 2026)
**What happened**: Job `1eab1172` with Russian title "я куплю тебе дом" (Cyrillic) failed with FFmpeg exit code 183. The temp subtitle file path contained Unicode characters: `temp_subtitles_zivert___я_куплю_тебе_дом_1770150285852.ass`.

**Root cause**: Python's `str.isalnum()` returns `True` for ALL Unicode alphanumeric characters (Cyrillic, Arabic, Chinese, etc.), not just ASCII. The code used `"".join(c if c.isalnum() else "_" for c in output_prefix)` to sanitize filenames, which allowed Cyrillic letters through because they're "alphanumeric" in Unicode. FFmpeg cannot handle Unicode characters in filter argument paths, causing file I/O errors.

**Fix**: Replace `c.isalnum()` with `c.isascii() and c.isalnum()` to only allow ASCII alphanumeric characters (a-z, A-Z, 0-9). This ensures temp file paths are safe for FFmpeg and other external tools.

**Locations fixed** (v0.115.2):
- `karaoke_gen/lyrics_transcriber/output/video.py:222` - `generate_video()` temp subtitle path
- `karaoke_gen/lyrics_transcriber/output/video.py:282` - `generate_preview_video()` temp subtitle path
- `karaoke_gen/utils/remote_cli.py:1970` - output folder name sanitization

**Pattern**: When sanitizing filenames or paths for external tools, always use ASCII-only checks. Don't assume `isalnum()`, `isalpha()`, or `isdigit()` are ASCII-only - they match all Unicode categories.

**Test coverage**: Added 10 comprehensive tests covering Cyrillic, Chinese, Arabic, emoji, and accented characters to prevent regression.

### Admin Job Restart Must Use Valid State Transitions (Feb 2026)
**What happened**: After fixing the Unicode bug (v0.115.2), job `1eab1172` was restarted using the admin "Full Restart" button. The restart triggered successfully, but then immediately failed with: "Invalid state transition for job 1eab1172: transcribing -> JobStatus.GENERATING_SCREENS. Valid transitions: ['correcting', 'failed']"

**Root cause**: The admin restart endpoint (`backend/api/routes/admin.py:2161`) was setting the job status to `transcribing` when `preserve_audio_stems=True`, then triggering the screens worker. The screens worker immediately tries to transition to `GENERATING_SCREENS` state. However, the state machine (`backend/models/job.py:STATE_TRANSITIONS`) doesn't allow `transcribing -> generating_screens` - only `transcribing -> correcting` or `transcribing -> failed`.

**Why this happened**: The code was written intuitively ("we're preserving audio stems and want to restart from screens, so set to transcribing") without checking the state machine's allowed transitions. The comment even said "Allows screens worker to run" but that was incorrect.

**Fix** (v0.115.3): Change restart endpoint to set status to `downloading` instead of `transcribing`. Looking at STATE_TRANSITIONS:
- `downloading` → `generating_screens` ✓ (valid)
- `audio_complete` → `generating_screens` ✓ (valid)
- `lyrics_complete` → `generating_screens` ✓ (valid)
- `transcribing` → `generating_screens` ✗ (invalid)

Using `downloading` is the safest choice because it's the most flexible entry state that allows transitioning to screens generation.

**Pattern**: When writing admin operations or restart logic that sets job status and triggers workers, always check `backend/models/job.py:STATE_TRANSITIONS` to ensure the target state allows transitioning to whatever state the worker will try to enter. Don't make assumptions about valid transitions - verify against the state machine definition.

### AudioShake Language Auto-Detection (Feb 2026)
**What happened**: Job `1eab1172` with Russian lyrics ("я куплю тебе дом") was transcribed by AudioShake, but the lyrics were translated to English instead of being transcribed in Russian. The transcription showed English words instead of Cyrillic characters.

**Root cause**: `karaoke_gen/lyrics_transcriber/transcribers/audioshake.py:152` was hardcoding `"language": "en"` in the AudioShake API request. This told AudioShake to transcribe/translate everything as English, regardless of the actual audio language.

**Fix** (v0.115.4): Remove the hardcoded language parameter from the API request. AudioShake supports language auto-detection when the `language` field is omitted. Tested with API call - omitting the language field allows AudioShake to auto-detect from 100+ supported languages (Russian, Chinese, Spanish, etc.).

```python
# Before (forced English):
data = {
    "targets": [{
        "model": "alignment",
        "formats": ["json"],
        "language": "en"  # ← Hardcoded
    }]
}

# After (auto-detect):
data = {
    "targets": [{
        "model": "alignment",
        "formats": ["json"]
        # Language omitted - AudioShake auto-detects
    }]
}
```

**Pattern**: When integrating with transcription/translation APIs, check if they support language auto-detection before hardcoding a language. Many modern APIs (Whisper, AudioShake, etc.) can auto-detect language, which makes the system work globally without configuration. Only hardcode a language when you need to force a specific output language or when the API requires it.

### Fonts in Docker
Base Docker images have no fonts. Install `fonts-noto-core`, `fonts-noto-cjk` for video rendering.

### Validate External API Format Support
Don't assume external APIs support all common formats. AudioShake only supports `.wav`, `.mp3`, `.aac`, `.flac`, `.aiff`, `.mp4`, `.mov` - NOT `.webm`, `.ogg`, `.m4a`, `.opus`. When remote flacfetch downloads YouTube audio as `.webm`, the lyrics worker must convert to FLAC before uploading. **Pattern**: Use a whitelist of known-supported formats and convert everything else, rather than trying to upload directly and hoping it works. Always check the API's supported format documentation.

### Cloud Run CPU Throttling Kills Background Tasks
Cloud Run throttles CPU to near-zero when the main request handler returns, even if background tasks are running. This caused lyrics processing (running as a FastAPI background task) to slow from 17-52 seconds to 8+ minutes, and instances being terminated mid-processing. **Fix**: Add `--no-cpu-throttling` flag to `gcloud run deploy`. Keep `--cpu-boost` for faster cold starts. **Diagnosis**: Look for "Application shutdown" in logs during long operations, and compare processing times (27x slowdown is a telltale sign).

### Cloud Run Premature Shutdown with Parallel Workers
When multiple workers run in parallel via BackgroundTasks, Cloud Run can shut down when one worker completes, killing others mid-processing. This happens because each worker endpoint returns quickly after spawning its BackgroundTask - when the audio worker's task completes, Cloud Run sees the container as idle. **Initial Fix**: Implement a `WorkerRegistry` that tracks active workers per job. Register at worker start, unregister in finally block. Add shutdown handler in FastAPI lifespan that calls `worker_registry.wait_for_completion(timeout=600)` before allowing shutdown. **Pattern**: `backend/workers/registry.py` provides the global registry; workers import and call `await worker_registry.register(job_id, "audio")` / `unregister()`.

### Cloud Run Jobs for Long-Running Workers (Better Solution)
The WorkerRegistry approach helped but didn't fully solve the problem - job c94cc9d6 was still killed mid-processing because Cloud Run sent "Shutting down user disabled instance" while lyrics worker was still running. **Better fix**: Use Cloud Run Jobs for long-running workers (lyrics, audio separation, audio download). Cloud Run Jobs run to completion without HTTP request lifecycle concerns. Workers have CLI entry points (`python -m backend.workers.lyrics_worker --job-id abc123`) and are triggered via `google.cloud.run_v2.JobsClient.run_job()`. Jobs can run up to 24 hours vs 30-minute HTTP timeout. Keep fast workers (screens, render) on HTTP with WorkerRegistry. **Pattern**: See `infrastructure/modules/cloud_run.py` for job definitions and `backend/services/worker_service.py` for triggering logic.

### Audio Downloads Must Use Cloud Run Jobs (Not BackgroundTasks)
Audio downloads via the guided flow (create-from-search, select audio source) used FastAPI `BackgroundTasks` to run downloads after the HTTP response returned. Cloud Run terminated "idle" instances (no active HTTP requests) within 1-2 minutes, silently killing downloads mid-progress. Jobs 51b8231d and 89e497b1 got permanently stuck at `downloading_audio` with no error. **Fix**: Move audio downloads to a Cloud Run Job (`audio-download-job`) just like lyrics and audio separation workers. The `audio_download_worker.py` extracts the download logic into a standalone process. **Defense in depth**: A Cloud Scheduler job runs every 5 minutes to detect and fail jobs stuck in `downloading_audio` for >10 minutes, enabling automatic retry.

### Add Progress Logging for Long Operations
Operations over ~30 seconds should log progress periodically (time-based, not count-based). Count-based logging like "log every 20 items" can miss entirely if items complete slowly. Time-based logging (every 30s) ensures visibility regardless of processing speed.

---

### AuthResult Has Tuple Unpacking But Not Subscripting

**Problem**: The `AuthResult` class returned by `require_admin` supports tuple unpacking via `__iter__` but NOT subscript access via `__getitem__`. Using `auth_data[0]` raises `TypeError: 'AuthResult' object is not subscriptable`.

**Misleading code**: Existing admin.py endpoints had incorrect type hints:
```python
auth_data: Tuple[str, UserType, int] = Depends(require_admin)  # WRONG type hint
admin_email = auth_data[0]  # Would get is_valid (bool), NOT email!
```

**Correct approach**: Access attributes directly:
```python
auth_data: AuthResult = Depends(require_admin)  # Correct type hint
admin_email = auth_data.user_email or "unknown"  # Use attribute access
```

**Why `auth_data[0]` appeared to work**: The `__iter__` method returns `(is_valid, user_type, remaining_uses, message)` - NOT email. Code using `auth_data[0]` was silently getting a boolean, not the admin email. This likely never caused visible failures because the value was only used in logs.

**Key insight**: When a class has `__iter__` for backward-compatible tuple unpacking but not `__getitem__`, prefer attribute access over index access. Type hints can be misleading if the codebase hasn't been updated consistently.

### Field Mapping Gaps in Manual Constructors (Feb 2026)
**What happened**: The `is_private` field was added to the `JobCreate` Pydantic model and the `Job` model, but `job_manager.create_job()` manually maps fields from `JobCreate` to `Job()` — and the `is_private` field was omitted from that mapping. The API accepted the field, the model had it, but it silently defaulted to `False` in Firestore because the constructor never included it.

**Root cause**: The constructor uses explicit field-by-field mapping (`Job(title=data.title, artist=data.artist, ...)`) rather than something like `data.model_dump()`. When a new field is added to the input model, it's easy to forget to add it to the manual mapping.

**Fix**: Add `is_private=data.is_private` to the `Job()` constructor in `create_job()`.

**Pattern**: When adding new fields to Pydantic models, trace the full path from API request -> model -> persistence to ensure the field is explicitly mapped at every step. Automated regression tests that verify round-trip persistence are essential — a test that creates a job with `is_private=True` and reads it back would have caught this immediately.

### Return Value Contract Mismatches (Feb 2026)
**What happened**: `job_manager.update_job()` returns `None` (no explicit return), but `admin.py` checked `if not success:` treating `None` as failure. Since `not None` is `True`, this caused ALL admin PATCH updates to return 500 errors — not just the private toggle.

**Root cause**: The calling code assumed `update_job()` returned a boolean success indicator, but the actual contract is void (returns `None`, raises on error). `success = await job_manager.update_job(...)` assigns `None`, and `if not success:` always evaluates to `True`.

**Fix**: Use `try/except` for void functions rather than checking return values:
```python
# ❌ WRONG - update_job returns None, not a boolean
success = await job_manager.update_job(job_id, updates)
if not success:
    raise HTTPException(status_code=500, ...)

# ✅ CORRECT - catch exceptions from void functions
try:
    await job_manager.update_job(job_id, updates)
except Exception as e:
    raise HTTPException(status_code=500, ...)
```

**Pattern**: When calling a function and checking its return value, verify what it actually returns. Use `try/except` for void functions rather than checking return values. This is closely related to the "Mocks Must Match Real Return Values" lesson — mocks that return `True` for a void function will hide this class of bug entirely.

---

## Testing Insights

### New Features Must Test the Summary Projection (Mar 2026)
When adding new fields that the dashboard needs, you must add them to **both** `SUMMARY_FIELD_PATHS` (Firestore projection) and `_SUMMARY_STATE_DATA_KEYS` (Python prune allowlist). The dashboard uses `fields=summary` which projects only listed fields — any unlisted field comes back as `undefined`. Unit tests that mock the job object directly won't catch this because they bypass the projection layer entirely. **Always add a regression test** asserting the field is in `SUMMARY_FIELD_PATHS` when introducing new fields the frontend depends on. The Change Visibility feature shipped with `is_private` missing from the projection, causing the button to always show "Make Private".

### Test Webhook Handlers with Unit Tests
Webhook handlers contain critical business logic. Test exact parameters passed to service methods, not just that "something happened."

### Test DTO-to-Entity Mapping
Testing webhook creates correct DTO isn't enough. Also test that manager/service copies all fields to entity.

### E2E Mocks Must Match Types
Mock responses must match TypeScript interfaces exactly. Silent failures from type mismatches are hard to debug.

### Mocks Hide API Contract Mismatches
When E2E tests use mocked API endpoints, the mocks define what you *think* the API is, not what it *actually* is. If frontend code calls a non-existent endpoint (`/api/jobs/{id}/lyrics`), a mock responding to that path will pass—but production will 404. **Pattern**: (1) Add unit tests that verify exact endpoint URLs, (2) Add at least one integration test that calls the real backend, (3) When mocks fail in ways that don't match prod, suspect a contract mismatch. Example: The "Add Reference Lyrics" feature had frontend calling `/api/jobs/{id}/lyrics` while backend expected `/api/review/{id}/add-lyrics`. Mocks used the wrong path too, so regression tests passed while production failed with 404.

### YouTube URL Downloads Must Happen Before Workers (Jan 2026)

**Problem**: Job 811ec4e5 (made_for_you order with YouTube URL) failed with "Failed to download audio file". Workers were triggered but `input_media_gcs_path` was null.

**Root cause**: The `_handle_made_for_you_order` webhook handler triggered workers directly for YouTube URLs without downloading audio first via `YouTubeDownloadService`. The correct flow (used in `file_upload.py` and `audio_search.py`) is:
1. Detect YouTube URL
2. Use `YouTubeDownloadService.download()` to download audio to GCS
3. Update job with `input_media_gcs_path`
4. THEN trigger workers

**Why tests didn't catch it**: The test `test_youtube_url_order_skips_search` mocked the entire `worker_service`, verifying only that `trigger_audio_worker.assert_called_once()`. The mock hid the fact that workers require `input_media_gcs_path` to be set, which only happens after `YouTubeDownloadService.download()` completes.

**Pattern for preventing similar bugs**:
1. **Test prerequisites, not just calls**: When testing worker triggers, verify all fields workers need are set BEFORE triggers
2. **Use call-order tracking**: Track sequence of operations to verify `download → update job → trigger workers`
3. **AST import validation**: Verify the handler imports and uses required services (same pattern as `test_job_creation_regression.py`)

**Example test pattern**:
```python
call_order = []

mock_youtube_service.download = AsyncMock(
    side_effect=lambda **kwargs: call_order.append('download')
)
mock_worker_service.trigger_audio_worker = AsyncMock(
    side_effect=lambda x: call_order.append('audio_worker')
)

# After calling handler...
assert 'download' in call_order, "YouTube download must be called"
download_index = call_order.index('download')
worker_index = call_order.index('audio_worker')
assert download_index < worker_index, "Download must happen BEFORE workers"
```

### Made-For-You Jobs Must Transition to DOWNLOADING Before Workers (Feb 2026)

**Problem**: Made-for-you orders with YouTube URLs (jobs 06cfea29, 984da08b) got stuck at `pending` status even though all processing completed successfully. Workers ran, `state_data` showed `audio_complete: true`, `lyrics_complete: true`, `screens_progress.stage: complete`, but the `status` field remained `pending`.

**Root cause**: The `_handle_made_for_you_order` function in `users.py` triggered workers for YouTube URL orders **without first transitioning the job from PENDING to DOWNLOADING**. The job state machine defines strict valid transitions:
- `PENDING` → `DOWNLOADING`, `SEARCHING_AUDIO`, `FAILED`, `CANCELLED` (only these are valid)
- Workers try: `PENDING` → `GENERATING_SCREENS` → `AWAITING_REVIEW` (INVALID!)

All status transitions after workers complete fail silently because they're invalid from `PENDING`.

**Why it was subtle**:
1. Workers completed successfully (no errors in logs)
2. `state_data` updates worked (they bypass state machine validation)
3. Only the `status` field failed to update (uses `transition_to_state` which validates)

**Fix**:
1. Immediate: Add `transition_to_state(job_id, JobStatus.DOWNLOADING)` before triggering workers
2. Robustness: Make `transition_to_state()` raise `InvalidStateTransitionError` by default instead of returning `False` silently
3. Pattern: Create centralized `job_manager.start_job_processing(job_id)` helper that handles transition + worker triggers atomically

**Robustness changes** (see `docs/archive/2026-02-02-state-machine-robustness-plan.md`):
- `InvalidStateTransitionError` exception with full context (job_id, from_status, to_status, valid_transitions)
- `validate_state_transition()` and `transition_to_state()` now have `raise_on_invalid=True` default
- `start_job_processing()` centralizes the pattern: validate prerequisites → transition → trigger workers

**Pattern**: Always verify state machine flow in webhook handlers. Use centralized helpers like `start_job_processing()` instead of duplicating transition + worker logic.

**Tests added**:
- `test_youtube_url_calls_start_job_processing_after_download` - verifies proper sequence
- `TestInvalidStateTransitionError`, `TestValidateStateTransitionRaisesBehavior`, `TestStartJobProcessing` in `test_job_manager.py`

### Made-For-You Order Emails Must Be Isolated From Audio Acquisition (Aug 2026)

**Problem**: Job 17dc6f48 (made_for_you order) failed on a YouTube "confirm you're
not a bot" download error, and the admin never received the "New Made-For-You Order
Received!" email. The error-fallback then crashed with
`'EmailService' object has no attribute 'send_email'`, so even the failure alert was lost.

**Root cause**: In `_handle_made_for_you_order`, both the customer order-confirmation
and the admin notification were sent *after* the fallible audio-acquisition step
(YouTube download / audio search). When acquisition raised, execution jumped straight
to the outer `except`, skipping BOTH emails. Separately, the fallback called
`email_service.send_email(...)` — a method that only existed on the *provider*
(`self.provider.send_email`), never on `EmailService` itself.

**Fix**:
1. Send the customer order-confirmation email **up-front**, right after job creation and
   *before* audio acquisition — the order is paid/confirmed regardless of whether the
   download or search succeeds. Wrapped so an email error is logged, not fatal.
2. Wrap the admin notification so an email hiccup on a successful order can't fake a
   `[FAILED]` alert.
3. Route the outer failure handler through `_send_mfy_failure_alert()` (never raises,
   HTML-escapes user input, tolerates `job_id=None`): success → normal admin
   notification; acquisition failure → `[FAILED]` admin alert while the customer is
   still confirmed.
4. Add a thin `EmailService.send_email()` passthrough to the provider so ad-hoc/plain
   emails (like the failure alert) work.

**Why tests didn't catch it**: `email_service` was a `MagicMock` in the handler tests,
so `mock.send_email(...)` auto-created the attribute and never surfaced the real
`AttributeError`. **Pattern**: for critical fallbacks, add at least one test that
exercises the real `EmailService` (only mocking `.provider`), and assert that a failure
in a *later* step (audio) does not suppress *earlier* side effects (the confirmation
email). Idempotency note: mark the Stripe session processed *before* sending the
confirmation so a webhook retry can't double-send.

### Use data-testid for E2E
Prefer `data-testid` over label/text selectors. They're immune to label changes and won't break when similar fields are added.

### Debounced Inputs for Formatted Controlled Components

**Problem**: Controlled number inputs with immediate formatting (e.g., `.toFixed(2)`) on every keystroke cause cursor jumping. When user types "2", the value updates to "2.00", and the cursor jumps to the end. User can't type multi-digit numbers like "12.34" smoothly.

**Root cause**: React's controlled input pattern updates `value` prop on every `onChange`, triggering re-render. When the value changes from "2" to "2.00", React resets the cursor position to the end.

**Solution**: Create a debounced input component with local state:
1. Maintain local string state while input is focused
2. Debounce updates to parent (e.g., 300ms) for live preview updates
3. Format and sync immediately on blur
4. Ignore parent updates while focused (user has control)

**Implementation pattern**:
```tsx
const [localValue, setLocalValue] = useState('')
const [isFocused, setIsFocused] = useState(false)

// Only sync from parent when not focused
useEffect(() => {
  if (!isFocused) {
    setLocalValue(value?.toFixed(2) ?? '')
  }
}, [value, isFocused])

// Debounce updates to parent
const debouncedUpdate = useCallback((val: string) => {
  if (debounceRef.current) clearTimeout(debounceRef.current)
  debounceRef.current = setTimeout(() => {
    onChange(parseFloat(val) || null)
  }, 300)
}, [onChange])

// Show local value when focused, formatted parent value when not
<Input
  value={isFocused ? localValue : (value?.toFixed(2) ?? '')}
  onFocus={(e) => { setIsFocused(true); e.target.select() }}
  onChange={(e) => { setLocalValue(e.target.value); debouncedUpdate(e.target.value) }}
  onBlur={() => { setIsFocused(false); onChange(parseFloat(localValue) || null) }}
/>
```

**Benefits**:
- Smooth typing experience (no cursor jumping)
- Live preview updates after debounce delay
- Formatted display when not editing
- Immediate sync on blur (no lost edits)

**When to use**: Any controlled input that needs formatting but must accept intermediate invalid states (partial numbers, decimals being typed, etc.). Common for number inputs with decimal formatting, currency inputs, percentage inputs.

**Testing**: Verify (1) typing multi-digit values doesn't jump cursor, (2) debounce fires after delay, (3) blur syncs immediately, (4) external updates respected when not focused. See `frontend/components/lyrics-review/__tests__/TimeInput.test.tsx` for comprehensive test suite.

### Mocks Must Match Real Return Values (Feb 2026)

**Problem**: PR #371 introduced a bug where admin reset always returned 500. The code checked `if not success:` after calling `update_job()`, but `update_job()` returns `None`, not a boolean. Since `not None` is `True`, the error was always raised.

**Why tests didn't catch it**: All 22 test mocks had:
```python
mock_jm.update_job.return_value = True  # WRONG - real method returns None
```

The mock returned `True`, so `if not True:` was `False` and tests passed. But in production, `if not None:` is `True`, causing 500 errors.

**Root cause**: Mocks were written based on an assumed API contract (boolean return) rather than the actual contract (void return, raises on error).

**Fix**:
1. Updated all mocks to `return_value = None` with comment explaining why
2. Added emulator integration test (`test_admin_reset_integration.py`) that uses real `JobManager`
3. Added explicit test `test_update_job_returns_none_not_boolean` to document the API contract

**Pattern for preventing this**:
1. **Mocks should match real signatures**: Check the actual method before setting `return_value`. Void methods should mock `return_value = None`.
2. **Add emulator tests for critical paths**: Integration tests with real services catch contract mismatches mocks hide.
3. **Document API contracts in tests**: Add explicit tests for non-obvious behaviors (`update_job` returns None, raises on failure).

**Code pattern**:
```python
# ❌ WRONG - assumes boolean return
mock_jm.update_job.return_value = True

# ✅ CORRECT - matches real API
mock_jm.update_job.return_value = None  # Real API: returns None, raises on error
```

### Emulator Tests Catch Real Bugs
Firestore emulator tests catch issues (like missing indexes) that unit tests with mocks miss.

### Playwright: Assertions Not Timeouts
Use `expect(locator).toBeVisible()` instead of `page.waitForTimeout()`. Assertions auto-retry; timeouts are flaky.

### Playwright: 'load' Not 'networkidle'
Use `waitUntil: 'load'` for audio-heavy pages. `'networkidle'` can timeout waiting for streaming audio.

### Always Test the Full Data Flow, Not Just Individual Components

**Problem (Jan 2026)**: Lyrics corrections made during human review were being silently discarded. Final videos rendered with raw transcription instead of user-corrected lyrics.

**Why tests didn't catch it**:
1. **Component tests were isolated**: LyricsAnalyzer tests verified corrections saved to server. InstrumentalSelector tests verified submission worked. But no test verified the *connection* between them.
2. **E2E tests used mocks**: Mock API responses always returned consistent data, hiding the fact that the real API returned different data than what was saved.
3. **Backend tests checked structure, not behavior**: The `test_routes_review.py` tests documented expected behavior but didn't actually test the endpoint logic.

**Root cause**:
- `POST /api/jobs/{job_id}/corrections` saved to `corrections_updated.json` ✓
- `GET /api/review/{job_id}/correction-data` returned `corrections.json` (original) ✗
- `POST /api/review/{job_id}/complete` received original data and overwrote the user's edits ✗

**The fix**: Make `get_correction_data` check for `corrections_updated.json` first (same pattern as `render_video_worker.py`).

**Prevention pattern**:
1. **Integration tests for data round-trips**: Test that data saved by component A is retrievable by component B
2. **Contract tests**: Verify endpoints return what other endpoints expect
3. **Real backend E2E tests**: At least one test per flow that hits the actual backend, not mocks
4. **When two workers use the same data, verify they use it consistently**: Both `get_correction_data` and `render_video_worker` needed to check `corrections_updated.json` first

**Test added**:
```python
def test_corrections_preserved_through_combined_review():
    # 1. Create job with original corrections
    # 2. Submit edited corrections (saves to corrections_updated.json)
    # 3. Fetch correction data (should return corrections_updated content!)
    # 4. Verify returned data contains the EDITED corrections
```

---

## Deployment Notes

### Cloud Run Timeouts
Set explicit `--timeout` for long operations. Default is 5 minutes. Max is 60 minutes for Cloud Run services.

### Cloud Tasks dispatch_deadline
Cloud Tasks has separate timeout from Cloud Run. Set `dispatch_deadline` on tasks for long-running operations.

### Two-Layer Timeout Pattern
For indefinite loops (like polling), use outer timeout (total duration) + inner timeout (per-iteration) with exponential backoff.

### Secret Manager Access
Service account needs `roles/secretmanager.secretAccessor`. Mount as env var or volume. Use GCP workload identity, not key files.

### Gemini: Developer API key, never Vertex (2026-10-01)
All Gemini calls use the **Gemini Developer API** (AI Studio key in Secret Manager
`gemini-api-key`, billed outside the nomadkaraoke project) via
`backend/services/gemini_client.get_genai_client()`; `aiplatform.googleapis.com` and
`generativelanguage.googleapis.com` are **disabled** in nomadkaraoke so no AI spend lands
on it. Key = `GEMINI_API_KEY` env (CI `--set-secrets` for the service, Pulumi for jobs),
else Secret Manager read at runtime. Rotate = add a secret version (new instances/job
executions pick it up). Classify failures with `note_gemini_failure(caller, exc)`:
quota/billing/key errors (not per-minute 429s) skip retries, degrade, and Discord-alert
at most once per 6h. (Supersedes the old "Vertex AI Auth" / "global location" notes —
the Developer API has no project/location.)

**Manual (non-Pulumi) changes made 2026-10-02 (admin@nomadkaraoke.com), after v0.262.0
deployed and Vertex `request_count` stayed at zero:**
- 02:46Z `roles/aiplatform.user` binding for `karaoke-backend` deleted (Pulumi, targeted).
- 02:47Z removed cross-project `roles/aiplatform.user` for
  `aquarius-backend@aquarius-fundraising-mvp.iam.gserviceaccount.com` (zero traffic).
- 02:48Z `gcloud services disable aiplatform.googleapis.com generativelanguage.googleapis.com`
  (no `--force` needed). Re-enable with `gcloud services enable ...` if ever required.
- 02:49Z deleted unused restricted API key `98073667-…` ("Generative Language API Key";
  0 valid requests in 30 days; undelete possible for 30 days via `gcloud services api-keys undelete`).
- `gemini-api-key` belongs to AI Studio project `gen-lang-client-0983596166` (number
  810524901596), billed to "Aquarius Billing". To swap keys: `printf '%s' "$KEY" | gcloud
  secrets versions add gemini-api-key --project=nomadkaraoke --data-file=-`, then roll the
  service (any new revision) — jobs pick it up on their next execution.

### LangChain: REST over gRPC
Use `langchain-google-genai` (REST) instead of `langchain-google-vertexai` (gRPC) to avoid silent hangs.

### Pulumi CI: Skip Preview
Use `pulumi up --skip-preview --yes` when CI service account can't run preview. Preview requires broad read permissions.

### Pulumi: Always Apply Locally Before Merging PRs
**Never rely solely on CI for Pulumi deploys.** Run `pulumi up` locally first, then merge the PR (CI re-runs as a no-op). This prevents partial state corruption when CI runners are preempted or fail mid-apply. Recovering from a partially-applied Pulumi state requires `pulumi cancel` → `pulumi refresh` → `pulumi import` → `pulumi up`, which is far more painful than just applying locally first.

### Spot VMs and Long-Running CI Jobs Don't Mix
Spot/preemptible VMs can be terminated at any time. Docker builds (10+ min) and Pulumi deploys are especially vulnerable — the PR #464 Pulumi deploy was itself preempted mid-apply, leaving state partially applied (3 runners deleted but not recreated). Fix: use a dedicated on-demand runner (`github-build-runner`) for `deploy-backend` jobs via the `docker-build` label. Recovery from interrupted Pulumi: `pulumi cancel` → `pulumi refresh` → `pulumi up` (may need `pulumi import` for resources created but not yet in state).

### Startup Scripts Must Be Idempotent (Mar 2026)
**Spot/preemptible VMs re-run startup scripts on every restart.** The GitHub runner startup script used `set -e` and non-idempotent commands (e.g., `gpg --dearmor -o file` fails if file exists). When all 3 runners were preempted and restarted simultaneously, the startup script died at the Docker GPG key step, leaving zero runners registered with GitHub. All self-hosted CI jobs queued indefinitely.

**Fix**: Remove `set -e`, add existence checks for all software (Docker, Python, Node, Java, Poetry, gcloud), use `install_gpg_key()` helper that skips if file exists, and always re-run the runner registration section. Also pin runner version and check for upgrades.

**Also**: Keep runner version updated — GitHub enforces minimum versions (e.g., 2.329.0+). The startup script had 2.321.0 hardcoded, which was too old to register even after the idempotency fix.

### Docker Disk Management
Self-hosted runners need aggressive disk cleanup. Use threshold-based (70%) not age-based cleanup.

### Version Sort for Artifact Selection (SUPERSEDED)
**Note:** This lesson is superseded by the "Immutable Deployment Pattern" below, which eliminates version sorting entirely.

Original lesson: When downloading multiple versioned files (wheels, tarballs), use `sort -V | tail -1` not `ls -t | head -1`. Files downloaded simultaneously have the same timestamp, so time-based sorting picks arbitrarily.

### Immutable Deployment Pattern for GCE Workers
When deploying to long-running VMs (like the encoding worker), avoid baking deployment logic into Packer images:

**Problem:** The encoding worker had recurring version mismatch issues because:
1. `startup.sh` was baked into the Packer image
2. Fixing logic required image rebuild + VM recreation
3. CI only warned on version mismatch, didn't fail
4. Multiple deployment vectors (CI, Pulumi, manual SSH) caused drift

**Solution:** Self-updating startup script from GCS:
1. Packer image contains minimal `bootstrap.sh` (~15 lines, rarely changes)
2. `bootstrap.sh` downloads real `startup.sh` from GCS on every service start
3. CI uploads `startup.sh`, wheel, and version manifest to GCS
4. CI **strictly verifies** deployed version - fails on mismatch

**Benefits:**
- Logic changes via CI, no Packer rebuild needed
- Fixed wheel path (`karaoke_gen-current.whl`) eliminates sorting bugs
- Version verification is mandatory, not optional
- Single source of truth (GCS), no drift from manual changes

See `infrastructure/encoding-worker/README.md` for implementation details.

---

## Performance Patterns

### Reuse LLM Model Instances
Create model instance ONCE before loops. Each `AgenticCorrector.from_model()` has 2s+ overhead.

### Thread-Safe Lazy Init
Use double-checked locking (`if not X: with lock: if not X: init()`) for shared resources in parallel code.

### Preload at Startup
Load SpaCy models, NLTK data, Langfuse handlers at container startup, not lazily during requests. Saves 60-200s on cold starts.

### Langfuse v3 OTEL Isolation
Langfuse v3 is built on OpenTelemetry. If `CallbackHandler()` is created without a pre-configured `Langfuse` client, it installs itself as the **global** OTEL tracer provider, capturing ALL spans (FastAPI requests, HTTP clients, etc.) - not just LLM calls. Fix: Initialize `Langfuse(tracer_provider=TracerProvider())` with an isolated provider BEFORE creating `CallbackHandler()`. See: https://github.com/orgs/langfuse/discussions/9136

### Cold Start Mitigation
Set `min-instances > 0` for Cloud Run services with heavy initialization.

### Never Call sync-over-async from FastAPI async Routes (Feb 2026)
Sync methods that internally create new event loops (`asyncio.new_event_loop()` + `loop.run_until_complete()`) will **block the FastAPI event loop** when called from `async def` routes or background tasks. The response body gets queued but never flushed because the blocked loop can't process I/O — causing 20-36s endpoint latency instead of <1s. **Fix**: Either (a) call the underlying async client directly with `await` (preferred — e.g., `await flacfetch_client.download_by_id()`), or (b) wrap sync calls in `await asyncio.to_thread()` / `loop.run_in_executor()` to run them in a thread pool. The `nest_asyncio` library is NOT a reliable workaround — it patches CPython internals and can cause deadlocks. See `audio_search.py` and `youtube_download_service.py` for the correct async patterns.

---

## Data & Storage

### Firestore 1MB Limit
Use subcollections for unbounded data (logs, events). Embedded arrays hit 1MB limit. When saving large objects to Firestore `state_data`, strip fields not needed for Firestore queries (e.g. `reference_lyrics`) and store full data in GCS instead. The Genius API occasionally returns non-lyrics content (screenplays, articles) that can bloat documents past 1MB.

### Firestore Timezone-Aware
Firestore returns timezone-aware datetimes. Compare with `datetime.now(timezone.utc)`, not naive `datetime.now()`.

### GCS Blob Paths vs URIs
Methods that accept paths typically want `bucket/path`, not `gs://bucket/path`.

### GCS Lifecycle Rules Can Delete Job Data
The GCS bucket has a lifecycle rule deleting objects under `uploads/` and `temp/` prefixes after 7 days. Style configuration (`style_params.json`) was stored under `uploads/{job_id}/style/` and silently disappeared for jobs not completed within a week. Fix: store job-scoped data under `jobs/` prefix (not subject to lifecycle rules), keeping `uploads/` only for genuinely temporary staging files.

### Library Caches Need GCS Sync
External library caches (like LyricsTranscriber) need explicit sync to GCS for persistence across Cloud Run instances.

### Cloud Run Horizontal Scaling
In-memory caches aren't shared across instances. Use GCS, Firestore, or Redis for shared state.

### Firestore Cache Invalidation
Firestore caches don't auto-invalidate. When upstream data changes (e.g., flacfetch update), provide admin UI to clear caches.

---

## Worker Patterns

### Sequential vs Parallel Workers
If worker B needs output from worker A, trigger sequentially. Use parallel only when inputs are independent.

### Extract Auth Into Jobs
Auth provides identity, not just access control. Store `user_email` on job for ownership association.

### Alternative Paths Need All Features
When adding alternative implementations (GCE vs local encoding), audit ALL side effects. Use orchestrator pattern to ensure all stages run.

### External Response Validation
Add defensive type checking for all external service responses. Lists vs dicts, missing fields cause cryptic failures.

### Thread All Encoding Outputs Through OrchestratorResult (Mar 2026)
The encoding pipeline (`LocalEncodingService`) created a `(With Vocals).mp4` file (3.4x smaller than the raw MKV), but `OrchestratorResult` had no field for it so it was silently dropped. Users got the 134MB raw MKV instead of the 39MB encoded MP4. **Pattern**: When adding output files to encoding, verify the full chain: `EncodingOutput` → `OrchestratorResult` → `_upload_results()` file_mappings → Firestore `file_urls`. Also beware of hardcoded file extensions — the temp directory saved `.mkv` files as `.mov`, causing Dropbox to receive mislabeled files.

### Cloud Run Job Retries Race With Manual Retries (Mar 2026)
Job 13b8adcf failed because Cloud Run Job `max_retries: 2` and a manual `/retry` call launched concurrent video workers. Worker A transitioned to `generating_video`, Worker B saw `generating_video` as valid (it was in the `validate_worker_can_run` allowlist), tried the same transition, failed, and marked the job `failed` — then Worker A tried `failed → encoding` and also failed. **Fix**: Remove in-progress states (`generating_video`, `rendering_video`) from the video_worker startup validation — if a job is already in those states, another worker is processing it. Also make `_validate_prerequisites` a hard failure, not just a warning.

### Encoding Worker Warmup Must Cover All Paths (Mar 2026)
The JIT startup design (frontend calls warmup on lyrics review page, VM boots during editing) only covered the happy path. Five of ten paths to encoding (retries, admin resets, pipeline chains, visibility changes) had no warmup — the encoding service retried blindly for ~90s against a TERMINATED VM. **Fix**: Call `ensure_primary_running()` at two layers: (1) in `trigger_video_worker`/`trigger_render_video_worker` for early start, and (2) as a fallback in `EncodingService._request_with_retry` on first connection failure. Defense in depth: frontend warmup → worker dispatch warmup → encoding retry warmup.

### Cold-Start Wait Must Be Active, Not Implicit in Retries (Apr 2026)
Follow-up to the warmup fix above: even with the fallback warmup, the retry loop was still sized for a deploy `systemctl restart` (~90s window — `MAX_RETRIES=7`, exponential backoff capped at 15s). When `ensure_primary_running()` started a TERMINATED VM, the retry loop would exhaust before the VM finished booting (typical cold boot 2–5 min). Job 2c577535 hit this on 2026-04-24 and failed with an empty error message ("GCE worker connection failed after 8 attempts: " — `str(aiohttp.ClientConnectorError)` is empty for some failures). **Fix**: discriminate between deploy-restart and cold-start using the `started` flag returned by `ensure_primary_running()`. If `started=True` (VM was actually TERMINATED), `await wait_for_worker_ready(vm_name, health_url)` — a two-phase poll (VM status → `/health` 200) with separate timeouts (120s + 180s). If `started=False`, the existing retry loop handles deploy restarts. **Lesson**: a "fallback warmup" that only kicks the start API and returns is half a fix. Cold starts need active readiness polling, separate from request-level retries. Also, always include `type(e).__name__` in connection-error logs — `str(e)` is unreliable across the aiohttp exception hierarchy.

### Brand Code Allocation Must Be Atomic (Feb 2026)
Two concurrent jobs both got brand code `NOMADNP-0012` because `get_next_brand_code()` scanned Dropbox folders to find the next number — a classic TOCTOU race condition. Jobs processed 0.86s apart both saw the same state. **Fix**: `brand_code_service.py` uses Firestore transactions to atomically allocate codes. Counter doc per prefix (`NOMAD`, `NOMADNP`) with `next_number` and `recycled` pool. E2E cleanup recycles numbers via `recycle_brand_code()`.

---

## Frontend Patterns

### Module-Level State in Next.js
Don't use module-level variables for state. They persist between navigations. Use React state or context.

### Zustand Module-Level Init
Zustand stores initialize once at module load. `setTimeout(fetch, 0)` runs on first import, not each navigation.

### Hydration-Safe Init
In Next.js with SSR, never auto-initialize async state at module load. Use `useEffect` after hydration.

### Feature Flags Sync Tab State
When feature flags hide tabs, sync `activeTab` state to remain valid: `useEffect(() => { if (!available.includes(active)) setActive(available[0]) }, [])`.

---

## Multitenancy

### Config-Driven Feature Flags
Store tenant config in GCS (`tenants/{id}/config.json`). Feature flags, branding, defaults in config, not code.

### Tenant Detection
Use subdomain detection in middleware. Disable query param detection in production to prevent spoofing.

### Middleware Mocking
When mocking tenant middleware, patch both the middleware import path AND the service factory function.

### Resilient Remote Worker Interactions (Feb 2026)

When a Cloud Run poller calls a stateful GCE worker, deployments can kill the poller mid-encoding. The worker completes but nobody receives the result — the job gets permanently stuck. Worse, re-submitting gets a 409 because the worker's in-memory dict still has the job.

**Three-part fix pattern:**
1. **Make worker endpoints idempotent** — return cached results for completed jobs, allow retry on failure, return status for in-progress jobs (instead of hard 409 reject)
2. **Handle all response types on the caller side** — `cached` → return immediately, `in_progress` → join the existing poll, `accepted` → normal flow. On 409 fallback, check job status before giving up.
3. **Add stuck-job detection** — flag jobs in `encoding` status >50 min without `updated_at` advancing. This catches the case where the poller dies entirely.

This generalizes the preview encoding pattern (`/encode-preview` was already idempotent; `/encode` was not).

### Deployment-Safe Encoding: Graceful Drain + Extended Retries (Mar 2026)

Even with idempotent endpoints (PR #413) and basic retry logic (PR #242), jobs can still fail during deployments. The original retry config (3 retries, ~14s total) was insufficient — a worker restart (download wheel, install, start uvicorn) takes 30-90 seconds. Job `25173cb3` failed on 2026-03-04 because it hit the encoding stage right as CI restarted the worker.

**Two-layer defense:**

1. **CI-side graceful drain** — Before restarting the encoding worker, CI polls `/health` for `active_jobs`. If jobs are running, it waits up to 10 minutes for them to finish. This is the primary protection — most deployments will simply wait for active work to complete before restarting.

2. **Client-side extended retries** — Increased from 3 retries / ~14s to 7 retries / ~90s with 5s initial backoff (capped at 15s). This is the safety net — if a job arrives during the brief restart window, it retries long enough for the worker to come back up.

3. **Poll failure tolerance** — Status polling now tolerates up to 5 consecutive failures (same pattern as flacfetch PR #446) instead of immediately failing the job on a single network blip. The worker restart takes the health endpoint offline temporarily, which was killing the poller even though the encoding was still running.

**Key insight:** Defense in depth matters. The CI drain prevents *most* conflicts, extended retries handle the *remaining edge cases*, and poll tolerance protects *jobs already in progress*. No single layer is sufficient alone.

### Deployment-Safe Encoding: Cloud Run Jobs (Mar 2026)

The three-layer defense above protects against the **GCE encoding worker** being restarted, but not against the **Cloud Run orchestrator** being killed. Job `43c0d519` (2026-03-08) got stuck because a Cloud Run Service deployment rolled out a new revision while the video worker was running as a `BackgroundTask`. Since the HTTP response had already been sent, Cloud Run treated the request as complete and killed the old instance — terminating the encoding orchestration mid-flight.

**Root cause:** `BackgroundTask` work runs after the HTTP response, so Cloud Run can kill it during deployment drain. The three-layer defense only protects the GCE worker connection, not the orchestrator's lifecycle.

**Fix:** Re-enabled Cloud Run Jobs for video encoding (`USE_CLOUD_RUN_JOBS_FOR_VIDEO=true`). This was built in PR #155 (Dec 2025) but the env var was dropped during the CI migration from `cloudbuild.yaml` to GitHub Actions. Cloud Run Jobs run to completion (up to 24h), immune to Service deployment rollouts.

**Key insight:** When migrating CI systems (cloudbuild.yaml → GitHub Actions), audit env vars carefully. A missing feature flag can silently disable critical protections. The infrastructure (Pulumi) and code existed but were inert without the env var.

---

## What We'd Do Differently

1. **Add Pydantic model field tests first** - Catches silent field issues immediately
2. **Use emulator tests from day one** - Faster feedback than deploying
3. **Design for async human review upfront** - Avoided rearchitecting later
4. **Keep docs minimal and current** - Less documentation, always accurate
5. **Check gitignore early for new directories** - Especially frontend `lib/` dirs

---

## Incident Insights

### NOMAD-1276: Validator Timing Race Condition (2026-03-02)

**Problem:** Post-job GDrive validator fired immediately after upload, before E2E test cleanup could delete test files. Validator saw all 1,276 files (including test files), reported "no issues," then cleanup deleted the test files, leaving NOMAD-1276 as a gap.

**Key lessons:**
1. **Fire-and-forget validation is risky** — When a validator runs alongside cleanup, the order matters. A 5-minute Cloud Tasks delay is a simple, reliable fix.
2. **Multi-step UI state can silently lose data** — The guided flow's `is_private` checkbox was in Step 3, but the job was created in Step 2 with the default value. Fixed by decoupling search from job creation: search now returns a session ID, and the job is created only at Step 3 confirm with all final values. See `docs/archive/2026-03-02-decouple-search-from-job-creation.md`.
3. **Cloud Run service naming matters for debugging** — The service is `karaoke-backend`, not `karaoke-gen-api`. Wrong name returns empty logs, wasting investigation time.
4. **Cross-folder gap detection needs global context** — Per-folder max misses trailing gaps when folders have different highest numbers. Use the global max across all folders as the upper bound.

### Verifying Request Bodies via Cloud Trace Request Size (2026-03-07)

**Problem:** A job was created with `is_private=true` but the user believed they selected "Published." No request body logging existed to prove what the frontend actually sent.

**Solution:** Cloud Trace captures `/http/request/size` on every span. By computing the exact byte length of the JSON body with `is_private: true` vs `is_private: false` (compact serialization, no spaces), the sizes matched exactly — 143 bytes for `true`, confirming the frontend sent `is_private: true`.

**Prevention:** Added two observability mechanisms:
1. **`creation_params`** — A dict stored on the job Firestore document capturing the user's original choices (`is_private`, `is_admin`, `created_from`). Persists forever, no log retention concerns.
2. **OTel span attributes** — `job.is_private`, `job.source`, `job_id` added to all 4 job creation endpoint spans. Searchable in Cloud Trace for 30 days.

**Key insight:** When investigating "what did the client send?", Cloud Trace request size can serve as a forensic tool even without request body logging. Compact JSON serialization (`JSON.stringify` with no spaces) is deterministic, so byte-level size matching is reliable.

### Timeline Metadata for Job Traceability (2026-03-07)

**Problem:** After shipping the "edit completed tracks" feature, tracing what happened to edited jobs was very difficult. Timeline events only had `status`, `timestamp`, `progress`, `message` — no output details. Cleanup operations (YouTube deletion, Dropbox removal) weren't logged to Firestore. Previous outputs were overwritten in `state_data` with no history. API endpoints (edit, admin-delete) logged to Cloud Run stdout but not to the job's Firestore log subcollection.

**Solution:**
1. **`TimelineEvent.metadata`** — Optional `Dict[str, Any]` field on timeline events. Completion events now capture `brand_code`, `youtube_url`, `dropbox_link`, `gdrive_file_ids`, `duration_seconds`. Edit/delete events capture `previous_outputs` and `cleanup_results`.
2. **`log_to_job()` helper** — Module-level function in `firestore_service.py` that writes to the job's Firestore log subcollection. Wraps errors silently so logging never breaks the caller. Used by API endpoints that previously only logged to stdout.
3. **Plumbed `timeline_metadata`** through `job_manager.transition_to_state()` → `firestore_service.update_job_status()`.

**Key insight:** The job's Firestore document (timeline + log subcollection) should be the single source of truth for "what happened to this job." Cloud Logging has retention limits and requires knowing which service to search. Timeline metadata makes the job self-documenting — any agent or human can read the timeline and understand the full lifecycle without cross-referencing logs.

### Store Processing Metadata When You Have It (Mar 2026)

**Problem:** During a data export for AudioShake lyrics correction feedback, we discovered that AudioShake `task_id` and `asset_id` were only held in memory during processing and never persisted. Recovery required paginating the AudioShake API and cross-referencing Cloud Logging — a multi-hour effort for data that was trivially available during processing.

**Solution:** Added `processing_metadata` as a top-level dict on the Job model, separate from `state_data` (mutable workflow state). Each worker writes its own section (transcription, separation, rendering, etc.) via `job_manager.update_processing_metadata(job_id, section, data)`, which uses Firestore dot-notation to atomically update one section without overwriting others. All metadata writes are wrapped in try/except — failures are logged but never fail jobs.

**Key insight:** "Store it when you have it." The cost of persisting a few extra fields is negligible; the cost of not having them later (log spelunking, API pagination, one-off recovery scripts) is enormous. When data flows through a worker during processing, capture the provenance metadata before it's lost. See `docs/archive/2026-03-10-store-job-processing-metadata.md` for the full design.

### Test the Contract, Not Just the Function (Mar 2026)

**Problem:** The processing metadata feature shipped with a silent bug: `_store_lyrics_processing_metadata()` expected `result["lyrics_dir"]` but `transcribe_lyrics()` never included `lyrics_dir` in its return dict. AudioShake IDs and correction stats were silently lost in production. The test suite had 24 passing tests and didn't catch it.

**Root cause (testing):** The test for `_store_lyrics_processing_metadata` hand-crafted its input: `transcription_result={"lyrics_dir": str(lyrics_dir)}`. This tested the function in isolation — proving it works *if given correct input* — but never verified the actual caller provides that input. The mock was "too helpful."

**Pattern — Contract tests:** When function A calls function B with data, test both:
1. **Unit test B** with controlled input (existing approach — still valuable)
2. **Contract test** verifying A's output contains the keys B expects

For this bug, the missing test was: "does `transcribe_lyrics()` return `lyrics_dir`?" — a one-line assertion that would have caught the bug before merge.

**Broader principle:** Non-fatal code paths (try/except that swallows errors) are especially dangerous. The metadata storage was designed to never fail jobs, which is correct — but it also meant the bug was completely silent. When testing non-fatal paths, assert on the *positive outcome* (metadata was stored), not just the absence of exceptions. A test that only checks "didn't crash" provides false confidence when the code is designed to never crash.

### Static Disposable Email Lists Are Insufficient (Mar 2026)

**Problem:** A community-curated blocklist of ~5,339 disposable domains (synced from GitHub) missed 40% of disposable signups in a 4-day period. Domains like `lxbeta.com`, `nghienplus.store`, and custom `.io.vn` vanity domains slipped through because they're too niche or new to be in any static list.

**Solution:** Tiered external API checking as a fallback after the static list: DeBounce (free, catches most) → verifymail.io ($25/mo, catches niche domains the free service misses). Auto-learn persists flagged domains to `manual_domains` so each domain only requires one API call ever. Clean domains are cached for 7 days.

**Key insight:** For abuse prevention, static lists give you a floor but not a ceiling. Real-time API verification services maintain much larger and more current databases. The tiered approach (free service first, paid service only for edge cases) keeps costs minimal while dramatically improving detection. In our test of 60 recent signups, the free DeBounce API caught 6 disposable accounts and verifymail.io caught 4 more that DeBounce missed.

### Lyrics Upload Race Condition: Admin Edits During Processing (Mar 2026)

**Problem:** When an admin updated a job's artist name while the lyrics worker was running, `upload_lyrics_results` reconstructed filenames from the updated Firestore values (`job.artist`, `job.title`), which no longer matched the files on disk generated with the original values. This caused "No corrections JSON found" errors even though the files existed.

**Fix:** Scan the lyrics directory for files by suffix pattern (e.g., `*(Lyrics Corrections).json`, `*(Lyrics Genius).txt`) instead of reconstructing filenames from Firestore job metadata. This decouples the upload from the current state of mutable job fields.

**Key insight:** Long-running workers should avoid re-reading mutable metadata to reconstruct local file paths. If a file was created earlier in the same pipeline, find it by pattern rather than reconstructing its name from state that may have changed. This is a variant of TOCTOU — the "check" (reading artist/title) and "use" (looking for the file) happen at different times, and the underlying data can change between them.

### Reference Lyrics Relevance Filtering: Data-Driven Thresholds (Mar 2026)

**Problem:** Lyrics providers often return wrong-song results for tracks with remixes, "feat." artists, or unusual naming. These irrelevant references pollute anchor/gap statistics and confuse correction tooling.

**Solution:** Added relevance filtering in `LyricsCorrector` — after anchor sequences are found, compute `(reference words in anchors) / (total reference words)` per source. Sources below 30% are rejected. The threshold was determined empirically by analyzing 168 source pairs across 81 production jobs: wrong-song sources maxed at 3.5%, correct-song sources started at 26.8%.

**Key insight:** Don't guess thresholds — measure them. A visual review tool showing side-by-side lyrics with match highlighting made it trivial to classify 168 pairs in minutes. The massive gap between wrong (0-3.5%) and correct (26.8%+) meant any threshold from 5-25% would work, but 30% provides safety margin. Always include a force-add override for edge cases where the transcription is bad (not the reference).

### Cloud Scheduler OIDC Tokens ≠ Admin Tokens (Mar 2026)

**Problem:** All 4 Cloud Scheduler → backend jobs (stale review processor, stuck job recovery, YouTube queue, disposable domain sync) were silently returning 401 since deployment. The auth system only validated admin tokens, Firestore tokens, and session tokens — it had no OIDC JWT validation. Cloud Scheduler sends a Google-signed OIDC JWT in the `Authorization: Bearer` header, which the auth service didn't recognize.

**Root cause:** A plan document incorrectly stated "The existing `require_admin` dependency handles OIDC via the Authorization header flow, so this works without changes." This was never verified, and the 401s went unnoticed because scheduler endpoints run in the background with no user-visible feedback.

**Fix:** Added OIDC token validation to `validate_token_full()` using `google.oauth2.id_token.verify_oauth2_token()`. Verifies the token is Google-signed and the `email` claim matches the configured backend service account.

**Key insight:** Background cron jobs need monitoring for auth failures — a 401 from a scheduler is silent by default. When adding new Cloud Scheduler endpoints, verify the auth flow end-to-end (check Cloud Logging for 200s after deployment). Don't assume OIDC "just works" with custom auth middleware — Cloud Tasks uses `X-Admin-Token` (custom header) for a reason, while Cloud Scheduler only sends OIDC.

### GCE Disk Cache Must Validate Content, Not Just URI (Mar 2026)

**Problem:** The GCE encoding worker's style asset disk cache (`/var/cache/karaoke-gen/styles/`) keyed on `SHA-256(GCS URI)`. When a file at a GCS path was replaced with different content (e.g., fixing corrupt 106-byte placeholder PNGs with correct 2.8MB files), the cache served the stale version indefinitely.

**Fix:** On cache hit, do a lightweight `blob.reload()` (HEAD request) to get the GCS object's current size. Compare with cached file size — re-download on mismatch. One metadata call per cache hit is a small price vs serving corrupt assets.

**Key insight:** Any local disk cache of remote objects needs a staleness check. URI-only cache keys assume content is immutable at that path — which is rarely guaranteed in GCS/S3. Size is the cheapest validation; for stronger guarantees, compare ETags or generation numbers.

### Don't Write Empty Sentinel Files to GCS (Mar 2026)

**Problem:** The review complete endpoint wrote `corrections_updated.json` to GCS even when no corrections were provided (e.g., admin API reset + complete without correction data). It wrote `{}` (empty dict). Downstream, render workers check `file_exists("corrections_updated.json")` — if present, they download and pass it to `CorrectionOperations.update_correction_result_with_data()` which does `updated_data["corrections"]`, causing `KeyError`.

**Fix:** (1) Root cause: Don't write `corrections_updated.json` unless the payload actually contains a `"corrections"` key. (2) Defensive: Both GCE and Cloud Run workers validate the downloaded JSON has the expected structure before processing, falling back to base result if not.

**Key insight:** When a file's existence is used as a boolean signal ("corrections were updated"), never write it with empty/invalid content. The existence check and content processing must agree on what constitutes a valid file. Apply defense in depth: fix the writer AND validate in readers.

### i18n: Keep Providers in Root Layout When Admin Pages Exist (Apr 2026)

**Problem:** The Phase 1/2 i18n pattern (public-website, karaoke-decide) stripped the root `app/layout.tsx` bare and moved all providers into `app/[locale]/layout.tsx`. This doesn't work for karaoke-gen because admin pages at `app/admin/` sit outside the `[locale]` route segment and need ThemeProvider/TenantProvider.

**Fix:** Keep shared providers (ThemeProvider, TenantProvider, ImpersonationBannerWrapper, ServiceWorkerRegistration, GoogleAnalytics) in root layout. Only add NextIntlClientProvider to `[locale]/layout.tsx`. Admin pages inherit root providers without locale context.

**Key insight:** When adding `[locale]` routing to a project with routes that should NOT be locale-prefixed (admin, API, etc.), don't blindly follow the "strip root layout" pattern. Keep shared providers in root so all route segments can access them.

### i18n: Mock next-intl in Jest by Loading en.json (Apr 2026)

**Problem:** Adding `useTranslations` to components caused 27 test suites to fail — Jest can't handle ESM exports from `next-intl`, and even after fixing that, tests that assert on English text (e.g., `screen.getByText("Review Lyrics")`) fail because the mock returns translation keys instead of English strings.

**Fix:** Mock `next-intl` in `jest.setup.js` with a function that loads the actual `messages/en.json` and resolves dotted key paths to real English strings. Tests see the same text users see, no test assertions need updating. The mock supports interpolation (`{count}`, ICU plurals).

**Key insight:** For i18n refactors, make the test mock return real translations, not keys. This lets existing tests validate that the i18n wiring produces correct output without changing every assertion. The mock is ~20 lines and eliminates hundreds of test updates.

### i18n: Non-Locale Links + Module-Level Fetch = Auth Wipe Race Condition (Apr 2026)

**Problem:** After adding `[locale]` routing, hash-based review links (`/app/jobs#/{id}/review`) in JobCard lacked the locale prefix. Clicking them loaded a redirect page (`LocaleRedirect`), which triggered the module-level `fetchUser()` in `auth.ts`. The redirect fired `window.location.replace()` almost immediately, aborting the in-flight fetch. The `fetchUser` catch block unconditionally called `clearAccessToken()`, wiping the user's session from localStorage. The user landed on the review page logged out.

**Fix:** (1) Add locale prefix to all hash-based links via `useLocale()`. (2) Make `fetchUser` check for `AbortError` before clearing auth — navigation-triggered aborts should not destroy the session.

## Multi-Singer / Duet Support (Apr 2026)

- The CDG composer (`cdgmaker/composer.py`) already supports up to 3
  singers, but the path had never been exercised against real inputs
  before this feature. Mitigation during rollout: manual validation
  with real tracks before PR merge.
- Word-level singer overrides render only in the MP4/ASS output. CDG
  is a line-level format (`SettingsLyric.singer` is an int per line);
  splitting lines at word boundaries would produce visually distinct
  display lines on the CDG and make the output worse, not better.
- Theme JSON gains an optional `singers` block under `karaoke` for
  per-singer color overrides. Themes without it fall back to the
  built-in blue/pink/yellow duet palette in `DEFAULT_KARAOKE_STYLE`
  (via `resolve_singer_colors`) — previously they collapsed to the
  flat theme colors, rendering all three "singers" identically.
- `build_karaoke_styles._make_style` must use `.get("font_size", 250)`
  rather than `karaoke_style["font_size"]`: themes stored in GCS don't
  always declare `font_size` at the karaoke-block level (the CLI /
  video-resolution param is the authoritative source and the caller
  overrides `s.Fontsize` after the factory returns anyway). Without
  the fallback, `/preview-video` and the ASS generator crash with
  `KeyError('font_size')`.
- CDG TOML structure for duets: ONE `SettingsLyric` with `text` that
  contains every visual line prefixed as `N|text` (e.g. `1|HELLO`,
  `2|WORLD`, `3|TOGETHER`). The composer parses `N|` per-line to
  override the lyric-level default singer. `config.singers` carries
  the palette in 1-indexed order. Visual-line breaks at segment
  boundaries are forced by prefixing the first word of each segment
  (except the first) with `/` so `format_lyrics` flushes `current_line`
  before starting the next singer's words.
- Countdown offset matters for CDG: video rendering pads vocals with
  a countdown intro which shifts segment times forward. CDG renders
  against the *unpadded* instrumental, so when loading segments for
  the CDG path, shift all times back by `countdown_padding_seconds`
  and drop any segment whose end is now <=0. Otherwise CDG lyrics
  drift 3 seconds behind the audio.
- Color model for duet rendering (shared by ASS and CDG, after the
  flip in commit `b2f20b43`): pre-sung text shows the singer's
  signature color (blue/pink/yellow) so performers can read ahead
  and see who sings what; the karaoke sweep turns words white. For
  CDG this is `active_fill=#FFFFFF, inactive_fill=<signature>`. If
  you ever think "white default, color on highlight" seems more
  obvious, remember that it removes the singer-identification cue
  and makes duet charts much harder to perform.
- Singer 1's blue was originally `#7070F7`; brightened to `#9AA8FF`
  (sky blue) because the original luminance was too close to dark
  navy backgrounds like `#111427`. When choosing CDG singer colors,
  consider the readable contrast against the theme's background
  color — CDG's 16-color palette leaves little room for subtlety.
- `is_duet` has to be latched True through the submit→complete flow.
  The InstrumentalSelector component's submit payload can send
  `is_duet: false` (it reads from `correctionData.is_duet` which
  isn't round-tripped through `/corrections`), and if the
  `complete_review` endpoint writes that unconditionally, a prior
  True from `submit_corrections` gets clobbered and the final render
  silently reverts to solo. Both local `ReviewServer` and cloud
  `backend/api/routes/review.py::complete_review` enforce an
  up-only latch.
- The GCE encoding worker (`backend/services/gce_encoding/main.py`)
  needs `is_duet` on its `RenderVideoRequest` model — plumbing it
  only through `render_video_worker.py`'s payload dict is insufficient
  because the worker's Pydantic model discards unknown fields.
- Duet CDG in the standard-encoding path requires `KaraokeFinalise`
  to know both `is_duet` AND receive a corrections JSON path; the
  LRC-based `generate_cdg_from_lrc` has no singer info so it always
  produces solo output. When `is_duet=True` + a corrections JSON is
  available, use `CDGGenerator.generate_cdg(segments=...)` instead.

**Key insight:** Module-level side effects that start async work (like `fetchUser()` on import) are dangerous when pages exist solely to redirect. The async work starts, the redirect fires, the fetch aborts, and error handlers run with destructive consequences. Either guard redirecting pages from triggering side effects, or make error handlers resilient to abort errors.

## Local ReviewServer Drift from Cloud Backend (Apr 2026)

The unified Next.js frontend is built once and serves both the cloud
deployment and the local CLI's `ReviewServer`. It does not branch its API
calls by mode — `createLyricsReviewApiClient(jobId)` always hits
`/api/review/{jobId}/...`. That means the local server is effectively a
contract implementation of `backend/api/routes/review.py`, and any route
added to the cloud side has to get an alias on the local side or the
review UI silently breaks (audio 404s, auto-save 404 spam, submit 404 on
`/v1/annotations`, etc.).

Things that are NOT worth locally implementing:

- **Audio editor endpoints** (`/api/review/{jobId}/input-audio-info`,
  `/audio-edit-sessions`, `/audio-edit/apply|undo|redo|submit|upload`) —
  only reachable via the `audio-edit` route type, which the local CLI
  never enters (it opens `/app/jobs/local/review` directly). Adding
  stubs here just invites drift; if they ever start being called from
  the review flow, fail loudly and revisit.

Things that *are* worth stubbing even without real persistence:

- **Review sessions** (`/sessions`, `/sessions/{id}`). `LyricsAnalyzer`
  probes the list endpoint on mount and the auto-save timer hits it on
  a schedule. Without a stub each local run spams 404s and surfaces an
  error on first load.

Operational note on reference_lyrics: the relevance filter rejects
Spotify hits with <30% relevance, which is the correct behavior when
the Spotify search returns a totally different song (a common failure
mode with unusual/long track titles like test fixtures containing
`(145s duet clip)` suffixes). A 0% match *should* be rejected. Users
can recover via the review UI's "Search All Providers" control with
`force_sources=["spotify"]` (registered at
`/api/review/{job_id}/search-lyrics`); no code change to the filter is
warranted.

## CJK Lyrics: Line-Splitting Must Use Display Width, Not Character Count (Jul 2026)

**Symptom:** A Japanese karaoke video (job `4dcca2d6`) rendered with lyric
lines overlapping and running off both screen edges.

**Root cause:** `SegmentResizer` gated/split lines on raw character count
(`len(text) <= max_line_length`, budget calibrated for Latin at 4K). East-Asian
*Wide/Fullwidth* glyphs render ~2.5× a Latin character, and CJK has no
inter-word spaces, so a Japanese line well under the *character* budget was ~2×
too wide for the frame. The karaoke ASS sets **no `WrapStyle`**, so libass
smart-wraps (style 0) a too-wide line onto a second physical row — which lands
on the next slot's fixed `y = first_pos + i*line_height` position and overlaps it.

**Fix:** Measure an **East-Asian display width** (`unicodedata.east_asian_width`
W/F → `WIDE_RATIO=2.7` units, else 1). For pure ASCII/Latin `display_width == len`,
so Latin/European output is byte-for-byte unchanged. Only the oversize *gate* uses
display width; wide-script segments are then split by **word-token packing**
(`_pack_words_into_lines`), which is boundary-safe (never cuts inside a multi-char
CJK token like `立ち向かう`) and counts the inter-token space the renderer emits.

**Gotchas for next time:**
- libass renders at ~0.70× the nominal ASS `Fontsize` — calibrate widths against
  that effective size (`lyrics_line.ASS_FONT_SCALE`), not the nominal 250px.
- The renderer emits a space after **every** word token (`lyrics_line.py`
  `transformed_text + " "`), which both inflates CJK width ~25% and is why CJK
  text looks oddly spaced-out. Dropping inter-CJK spaces is a separate improvement.
- A wordless oversized segment must be **preserved**, not split — the word-matching
  splitters map zero words and would return `[]`, silently dropping lyrics.
- The CJK font is a **system fallback** (Noto Sans CJK); the configured karaoke
  font (Montserrat/Avenir) has no CJK glyphs. See `video_generator._find_cjk_font`.

## Long-Running Workers Must Be Fenced Against Supersession (Aug 2026)

**Symptom:** An operator reset a `rendering_video` job via the admin "Review"
button, then the job flipped itself to `failed` seconds later with *"Invalid
state transition … in_review -> instrumental_selected"* (job `7f457087`). The
reset was fine; the job died on its own.

**Root cause:** Admin reset hard-writes the status backwards but does **not**
stop the render worker already running on the encoder. When that render
finished it ran its normal terminal transition (`rendering_video ->
instrumental_selected`), now illegal, and the worker's generic `except
Exception` handler called `fail_job()` — clobbering the operator's reset. A
classic stale-worker / lost-update race: whoever finishes last wins, and the
loser is a perfectly good reset.

**Fix (v0.192.4):** Fence long-running render/video workers against
supersession with two independent nets (`backend/workers/supersede.py`):
1. **Status fence** — re-read the job before writing outputs / transitioning;
   if it's no longer in the status this worker owns, discard the result.
2. **Generation fence** — `state_data.worker_generation`, atomically
   `Increment`ed by every admin reset *and* every render/video trigger. A worker
   captures it at start; if it later differs, a newer run took over.
Plus a targeted `except InvalidStateTransitionError` **before** the generic
handler in both workers: a terminal transition that became illegal is treated
as supersession (log + `return False`), never `fail_job()`.

**Principles for next time:**
- A worker must **never** `fail_job()` because its *own* success transition
  became illegal — that only happens when something deliberately moved the job.
- Bump the fence at the **trigger choke point** (`trigger_render_video_worker` /
  `trigger_video_worker`), so every run gets a unique generation without having
  to hunt down every caller. Cloud Tasks/Run retries re-invoke the worker (not
  the trigger), so they keep the same generation — correct, it's the same run.
- Check the fence **before writing outputs**, not just before the terminal
  transition — otherwise a stale render can overwrite a newer render's video.
- Test-isolation gotcha: assert an atomic bump via
  `patch("google.cloud.firestore_v1.Increment")` + `assert_called_once_with(1)`,
  not `isinstance(..., Increment)` — another test in the suite replaces the
  firestore module with a mock, so real-vs-mock class identity flakes.

## Server-Created Jobs Must Fit the Dashboard's UI Assumptions (Aug 2026)

**Symptom:** A paid "Made for you" Stripe order auto-created its job perfectly
(webhook → `_handle_made_for_you_order`, job `b092648c` at
`awaiting_audio_selection` with 10 audio sources found, admin notified) — yet
the operator saw *nothing* on the dashboard and re-created the job by hand,
producing a duplicate.

**Root cause:** Two UI assumptions that only hold for *self-service* jobs:
1. The dashboard filtered out **all** `awaiting_audio_selection` jobs, because
   for a self-service user those are mid-wizard and owned by the guided-flow
   component. Made-for-you jobs are created **server-side** by the Stripe
   webhook, so they sit at that same status with **no active wizard session** —
   and got silently dropped.
2. The admin notification email's "Open Job" button linked to bare `/app/`,
   i.e. the exact page that filters the job out.

**Fix (v0.192.5):** `shouldShowJobOnDashboard()` keeps `made_for_you` jobs
visible at `awaiting_audio_selection` (hiding only self-service ones); added
`made_for_you`/`customer_email` to `SUMMARY_FIELD_PATHS` so the summary payload
carries the flag; the email now deep-links to
`/app/?admin_token=…&status=awaiting_audio_selection` (dashboard honors a
`status` URL param).

**Principles for next time:**
- A UI filter written for one creation path (interactive wizard) will silently
  swallow items from another path (server/webhook). When adding a server-created
  job that reuses an interactive status, audit every place that status is
  special-cased in the frontend.
- A notification's action link must point at a view that actually **renders the
  item** — verify the deep-link, don't assume "/app shows everything".
- Any field a frontend filter branches on must be in `SUMMARY_FIELD_PATHS`, or
  it arrives `undefined` and the branch silently takes the wrong path.

**Recurrence (Sep 2026):** fiverrbot parks orders with no recommended audio at
`awaiting_audio_selection` via `POST /api/audio-search/search` (owner
`fiverr@nomadkaraoke.com`, not `made_for_you`), expecting the admin to click
Select Audio in `/app` — and they were hidden by the same filter (job
`bdf35771`). Worse, the viewer's **own** jobs were hidden too, so gen's
"Choose different audio" (stalled-torrent recovery, v0.250.0) moved a job to
this status and its card, with the picker it had just opened, vanished. The
wizard reason for hiding no longer holds (the guided flow searches via
`searchStandalone` and never creates a job at this status). Fix (v0.251.0): show
every `awaiting_audio_selection` job. Admins get a "Show Jobs Awaiting Audio"
switch in the account menu (`showAwaitingAudioJobs` in `lib/admin-settings.ts`,
default on) that hides only **other accounts'** non-made-for-you jobs there.

---

## Spike-based alerting is blind to novel low-volume failures (NOMAD-1632 follow-up, v0.223.0)

**Context:** The production error monitor only alerts on a *spike* — `current_count`
must exceed a rolling average by a multiplier and clear a min-count floor. A brand-new
error has `rolling_avg == 0`, so it is mathematically never a spike. When a fix's new
guard over-fired and failed exactly 2 real jobs with a never-before-seen error string,
nothing paged; Andrew noticed failed jobs in the UI ~a day's-worth of risk later.

**Fix (D1):** a **universal net** independent of the spike detector —
`backend/services/ops_alerts.py` hooks the single status-write chokepoint
(`FirestoreService.update_job_status`) on any transition to `FAILED` and sends an
immediate Discord alert, de-duped by a normalized error signature; **novel signatures
always alert** regardless of count. Best-effort (never raises into the status write),
gated to deployed envs, skips test/dev.

**Principles for next time:**
- Spike/threshold detectors are for *volume regressions*, not *existence* of a new
  failure. Always pair them with a per-event net on the terminal failure transition.
- Put the net at the **single chokepoint** every path funnels through (here the
  Firestore status write), not at each caller — that's what makes it universal and
  future-proof.
- A new *enforcement* guard is itself a change that can fail: ship it **shadow-first**
  (log + alert, don't fail — see G1 `publish_completeness.py`), distinguish
  "recoverable/empty" from "wrong result", and fail **open** on uncertainty.
- Detect silent *partial success* at the **publish boundary** (what *should* have
  shipped vs what did), and make the metadata backstop validate a just-published
  track's **own** completeness same-run, not only via global-max gap math (D2).

## A shadow check must run after the last recovery step (NOMAD-1783, v0.276.3)

**Context:** The publish-completeness SHADOW alert fired for NOMAD-1783 ("missing lossy
4K MP4, 720p MP4, CDG zip") but the release was complete a minute later. Drive returned
a one-off `HttpError 500 internalError` on resumable-upload init; `gdrive_service`
only retried connection errors, so the orchestrator's whole Drive upload was dropped.
The worker's second "native" Drive pass (`_handle_native_distribution`, which runs when
`gdrive_files` is empty) re-uploaded all three, but: the shadow check had already run
inside the orchestrator; the fallback pass didn't ship the original-vocals guide (kjbox
"Original Vocals" slider); and the main path then wrote the orchestrator's empty
`gdrive_files` + stale "Google Drive upload failed" warning over the recovered state.

**Fix:** Drive 429/5xx are retried like connection errors (`is_transient_error`);
`generate_video_orchestrated` defers the check (`defer_publish_completeness_check`)
until after the fallback pass, adopts the fallback's ids and drops the stale warning
(`_adopt_fallback_gdrive_upload`); the guide path rides on `OrchestratorResult` so the
fallback ships it too.

**Principles:** run a completeness/consistency check at the point where *no further
recovery can happen*, not where the first attempt ends. When a fallback pass exists,
its result must flow back into whatever is persisted, or the persisted state lies.

## BackgroundTasks Cannot Survive Deploys — And the Shutdown Hook That "Protects" Them Never Runs (Sep 2026, v0.224.0)

**Context:** Tenant-E2E run #107 failed: job `41e06b90` froze at `rendering_video`
even though the GCE encoder finished the render and uploaded every output. A backend
deploy landed mid-render. The render worker ran as a FastAPI BackgroundTask on the
Cloud Run service; the deploy retired the old revision, SIGTERM arrived, and its last
log lines were uvicorn's `Shutting down` / `Waiting for background tasks to complete`
— then nothing. Nobody ever polled the encoder again.

**The load-bearing wrong belief:** `main.py`'s lifespan shutdown hook (worker-registry
wait + `park_active_render_jobs_for_shutdown()`) was built for exactly this scenario
and commented "Cloud Run gen2 default termination grace period is 600s. We wait up to
480s…". Both halves were wrong:

1. **Cloud Run services SIGKILL ~10 seconds after SIGTERM**, not 600s.
2. **Uvicorn runs lifespan shutdown only AFTER all background tasks complete.** A
   render task with 30 minutes left keeps uvicorn stuck in its bg-task wait until
   SIGKILL — so the parking hook is architecturally unreachable in the one scenario
   it exists for. It had never once fired in anger.

Three other layers also failed to save the job, each for a structural reason:
- **Cloud Tasks retry** — defeated by design: the worker endpoint returns 200
  immediately and does the work post-response, so the queue considers the task done
  seconds after dispatch (`dispatch_deadline=1800s` protects nothing).
- **`recover-stuck-jobs`** — keyed on `updated_at` staleness > 45 min; correct as a
  slow safety net, but slower than the tenant E2E's 30-min render budget and a
  ~50-60 min stall + wasted re-render for a real customer.
- **Worker-side completion** — the GCE encoder finished and uploaded to GCS, but
  results are pull-only (backend polls); there is no completion push, so a dead
  poller means a done-but-unrecorded render.

**Fix:** run the render worker as a **Cloud Run Job** (reuse `video-encoding-job`
with a `render_video_worker` args override; flag `USE_CLOUD_RUN_JOBS_FOR_RENDER`,
mirroring the 2026-03 `USE_CLOUD_RUN_JOBS_FOR_VIDEO` fix for the identical incident
one stage later in the pipeline). Job executions run to completion; service deploys
can't touch them. The job env also sets both `USE_CLOUD_RUN_JOBS_FOR_*` flags so the
render execution's in-process trigger of the video worker dispatches a Cloud Run Job
too instead of regressing to the vulnerable path.

**Principles for next time:**
- **Any work that outlives its HTTP response on Cloud Run is presumed dead on every
  deploy.** BackgroundTasks are only acceptable for work that completes in seconds.
  Long orchestration belongs in Cloud Run Jobs (audio-download, lyrics, separation,
  video encode, and now render all migrated for this exact reason — when one worker
  gets this fix, audit the *other* workers for the same pattern; render sat
  vulnerable for 6 months after video was fixed).
- **A graceful-shutdown hook is untested until it has provably fired.** Uvicorn's
  shutdown ordering (bg tasks → lifespan) plus Cloud Run's 10s kill window made ours
  dead code. If a safety net matters, verify it in logs during a real deploy.
- **Returning 200-then-working silently discards the queue's retry semantics.** If
  you accept work via Cloud Tasks, either do the work in-request or make sure some
  other mechanism owns retries.
- **Exit codes are API when Cloud Run Jobs retry:** `process_render_video` handles
  its own failures (park/fail/supersede), so the CLI exits 0 on any clean return and
  1 only on an escaped crash — otherwise `max_retries=2` would re-enter jobs that
  already moved to a non-render state.

## Lyrics-review "Waveforms" mode — two React/CSS gotchas (Sep 2026, v0.227.0)

Added a third Synced Lyrics view ("Waveforms") that renders a compact inline copy of
the Edit Segment timeline (`TimelineEditor`) per segment. Full write-up:
`docs/archive/2026-09-17-waveforms-review-mode-plan.md`. Two bugs worth remembering:

- **Never call a parent's setState from inside a `setState` updater.** The per-row
  `WaveformSegmentRow` committed its dragged timing on mouse-up via
  `setWords(cur => { onCommit(recompute(cur)); return cur })` — reading the latest words
  through the updater. React runs updater functions *during render*, so `onCommit`
  (which calls the parent's `updateDataWithHistory` → `setHistory`) fired a parent
  update mid-render: *"Cannot update a component while rendering a different component."*
  Fix: keep a `wordsRef` synced alongside the `words` state and read `wordsRef.current`
  from the event handler — never call outward-facing callbacks from inside an updater.
- **`overflow-hidden` on a bar clips anything positioned *above* it.** The
  AI-correction "ghost" (original text, struck-through) floats above its word bar via
  `absolute bottom-full`, so it's a visual child that lives outside the bar's box.
  Adding `overflow-hidden` to the bar (to truncate long word text) silently hid the
  ghost. Truncate the inner text span (`truncate min-w-0`) instead of clipping the bar.

Also: colour-code the bars with the **exact** `HIGHLIGHT_CLASSES` tints the Advanced
pills use (not hand-picked solids) so the two views read identically, and persist the
view mode under a new `lyricsReviewViewMode` enum that migrates the old
`lyricsReviewAdvancedMode` boolean.

### Encoding-worker disks: shrink via in-place boot-disk swap, not Pulumi replace (2026-09-26)

- Workers used ~8-15 GB of their 100 GB boot disks. Shrunk to 50 GB (Packer image
  `disk_size` 100→30 — a disk can't be smaller than its source image).
- Changing `boot_disk.initialize_params.size` in Pulumi means replace (or an
  impossible in-place shrink); replacing a c4d/n4d/c2d VM needs capacity that may be
  stocked out for hours. Instead: while TERMINATED, detach + delete the old boot disk,
  create a new one from the new image, attach `--boot --device-name=persistent-disk-0`,
  then `pulumi refresh --target` the instance → no diff. No compute allocation needed.
- New hyperdisks default to paid IOPS/throughput above the free 3000/140 baseline —
  always pass `--provisioned-iops=3000 --provisioned-throughput=140` (Pulumi doesn't
  set them because boot-disk init params force replacement).
- A gcloud `family=X` filter is a word-boundary regex (`gha-runner-gpu` also matches
  `gha-runner-gpu-windows`), and an invalid filter errors to stderr with empty stdout
  — pipelines that treat empty output as "nothing to do" silently no-op. The runner
  image prune step did this for months (31 images, ~$18/mo).


## Labeling a variant track = change `job.title`, not the output config (Sep 2026, v0.242.0)

When the audio editor's tempo change shipped, the question was where to put the
"(90% Tempo)" label. `job.title` is the right place, for two reasons:

- **It's the display title and every output reads it**: screens, CDG title, filenames,
  Dropbox/GDrive/kjbox mirror, YouTube, downloads and emails. Folding a suffix into only
  `OrchestratorConfig.title` would miss screens, emails, downloads and the
  Dropbox-cleanup code that rebuilds the folder name from `job.title`. Search terms
  belong in `lyrics_title` / `audio_search_title`, so pin the original there.
- **YouTube server uploads replace same-titled videos** (`replace_existing=True` deletes
  any channel video whose title matches case-insensitively). An unlabeled variant of a
  song already on the channel would *delete the original video*. Any future variant
  (key change, clean edit, …) must change the title for this reason alone.

Also: any user-facing text that quotes the label must inject it as a placeholder.
Translators "helpfully" localized `(90% Tempo)` → `(90% Темп)` / `(90 % Tempo)`,
which doesn't match what's actually published.

**Follow-up (v0.242.1):** the "edit audio first" option (`state_data.requires_audio_edit`)
was only honored by the audio-download worker. File uploads — and the URL/search
fallbacks — go through `JobManager.start_job_processing`, which ignored it, so those
users never saw the audio editor. `start_job_processing` now parks such jobs via the
shared `enter_audio_edit` helper. Any new "audio just arrived" path must go through one
of these two gates.

## GCS Autoclass bumps `updated`; S3 HEAD needs GetObject (2026-09-26 cost cuts)

- **Autoclass / lifecycle storage-class transitions change an object's `updated`
  timestamp** (it tracks any metadata change). Anything that detects "changed since
  last run" via `blob.updated` will treat every cooled object as new — and reading it
  pulls it straight back to Standard, defeating Autoclass. Use `time_created` (the
  current generation's creation time) for content-change detection. The DR
  `gcs_sync.py` was switched before Autoclass was enabled on the job-files bucket.
- **S3 HEAD on an existing key returns 403 without `s3:GetObject`** (404 only for
  missing keys when you have `s3:ListBucket`). The write-only `backup-writer` IAM user
  therefore failed every *overwrite* for 12 days after #997 added a HEAD-based
  "already uploaded?" check. Use `ListObjectsV2` for existence/size checks with that
  user, and test new S3 calls against the real least-privilege credential.
- **Removing a serverless VPC connector from a gcloud-deployed Cloud Run service needs
  `--clear-vpc-connector`**: just dropping `--vpc-connector` from `gcloud run deploy`
  keeps the existing setting. Detach every service/job before deleting the connector.

## A public GCS bucket makes the backend read its own stale writes (2026-09-28, v0.245.3)

`karaoke-gen-storage-nomadkaraoke` had an out-of-band `allUsers` objectViewer grant
(added by hand 2025-12-22 to host a one-off `public/job-inspector.html`; never in Pulumi).
Besides exposing every customer file to anonymous listing, it changed caching: GCS serves
publicly readable objects without an explicit Cache-Control as `public, max-age=3600`,
and **authenticated API reads can be answered from that edge cache too**. A tenant created
in the admin console was "Theme not found" for new jobs because the backend downloaded the
pre-tenant `themes/_metadata.json` two minutes after it was rewritten.

- Never make the main bucket public for convenience — host debug pages elsewhere or sign a URL.
  `public_access_prevention="enforced"` is now set in Pulumi so a stray grant can't take effect.
- Mutable JSON is written `no-store` and `download_json` reads the live generation
  (`bucket.get_blob` → generation-pinned download), so this class of staleness can't recur.
- Removing an IAM member that Pulumi doesn't manage needs an explicit
  `gcloud storage buckets remove-iam-policy-binding`; PAP=enforced blocks it meanwhile.

## Tenant Dropbox delivery: path + prefix + folder, and jobs snapshot at creation (2026-09-30, v0.254.0)

The Randy Vild tenant was created with a blank (optional) Dropbox path, so every job was
download-only and the completion email said "Here's the dropbox folder…" followed by
`[Dropbox URL not available]`. Three traps, now closed in `tenant_admin_service`:

- **Both fields or neither.** The worker only uploads when `dropbox_path` AND `brand_prefix` are set;
  one without the other silently skipped delivery.
- **A brand-new folder broke the first job.** The first allocation for a prefix scans the folder
  (`BrandCodeService._get_initial_next_number`) and `files_list_folder` raised `not_found`.
  Tenant create/update now creates the folder, and `list_folders` treats a missing path as empty.
- **Jobs copy distribution settings at creation.** Fixing the tenant config doesn't reach in-flight
  jobs — backfill `dropbox_path`/`brand_prefix` on their docs.

Backfilling already-completed jobs without routing GBs through a laptop: `GET
/api/admin/jobs/{id}/files` returns signed URLs, and Dropbox `files_save_url` makes Dropbox fetch
them server-side. Fire them **sequentially** — ~25 concurrent `save_url` jobs gave random
`download_failed`s that all succeeded on a one-at-a-time retry. (`redistribute_video` isn't usable
from the API service: 4K finals are ~1.7 GB and Cloud Run `/tmp` counts against its 2 GiB.)

## RTL karaoke: libass lays Hebrew/Arabic out LTR unless told otherwise (2026-09-30, v0.255.0)

A Hebrew job (5710831e, Omer Adam – "שני משוגעים") shipped with the lyrics laid out *and*
highlighted left-to-right, and a title card of "?" boxes. Reading the frames by eye got
the diagnosis wrong the first time; pixel measurement against Chrome-rendered references
got it right. What we learned (verified on prod's static ffmpeg 7.0.2 and libass 0.17.x):

- **`Encoding=0` forces LTR paragraphs** ("VSFilter compat"). The `{\kf}` before each word
  splits the line into runs, so each Hebrew word is shaped correctly but the words go
  left→right. `Encoding=-1` = auto direction per line; LTR lines are unaffected.
  `build_karaoke_styles` now forces it regardless of theme.
- **`\kf` always wipes left→right within a word** ([libass#406](https://github.com/libass/libass/issues/406)).
  `{\frz180\frx180\fry180}` (visually a no-op) flips the wipe since libass 0.15, without
  splitting words, so Arabic still joins. `{\r}` resets it, so re-emit after every reset.
- **With `\an8`, libass centres a `\p1` drawing's width on its position**, ignoring the
  shape's own coordinates. Mirror lead-in geometry accordingly.
- **PIL doesn't do per-glyph font fallback; libass does.** Anything measured or drawn with
  PIL (title cards, lead-in placement) must pick a font that covers the text
  (`karaoke_gen/utils/font_fallback.py`) and scale it like libass does
  (`upem / (usWinAscent + usWinDescent)`, not a fixed 0.70).
- **macOS libass (CoreText provider) ≠ prod (fontconfig).** Different fallback fonts, no CJK
  fallback. Verify rendering in Linux (`scripts/run-render-tests-linux.sh`).
- **Dropped sub-0.1s word gaps made the highlight run early** (up to 0.22s by line end on
  this job). Karaoke tags now come from one absolute centisecond timeline.

## Stripe Checkout E2E: self-heal instead of chasing selectors (2026-10-03)

Stripe's hosted checkout broke the daily E2E five times in six months (radio→button chooser,
card-only layout, nested iframe, relabelled name/ZIP, hidden "Pay with card" overlay). Each fix
added another selector variant — and each next change still needed a human. Lessons:

- **Verify sub-goals, don't trust actions.** Run #192 "selected Card" (it found nothing to
  click), carried on, and failed later on a symptom. Every step now has a `verify`
  postcondition; a variant only counts if the postcondition holds.
- **Self-heal into data, not code.** The LLM fallback's output is a serializable recipe
  (semantic role/name/text targets, never snapshot refs), promoted to `learned-variants.json`
  by an auto-merging, data-only PR — safe to merge unattended and replayed without the LLM.
- **Bot PRs hit three invisible merge gates** (found live on #1117): (1) their
  `pull_request` CI run is created "action_required" and, unrun, supersedes a passing
  dispatched CI Gate — approve it via `POST /actions/runs/{id}/approve`; (2) GitHub's new
  ruleset default `require_extra_approval_for_unattributed_changes: true` demands a human
  approval for bot-authored changes even with 0 required reviews — set false explicitly;
  (3) review threads must be resolved → `@coderabbitai ignore` in bot PR bodies.
- **Never send card data to an LLM.** Placeholders substituted locally + redacted snapshots +
  masked screenshots; tests assert the prompt contains no secrets.

See `docs/TESTING.md` § Self-Healing Stripe Checkout.

## Encoding worker: a degraded fallback that "works" is worse than a crash (2026-10-06)

The primary encoding VM booted before its network was up. The bootstrap's one GCS download
failed and it silently ran the image's fallback startup script, which wrote an env file
missing both the API key and `GCE_METADATA_MTLS_MODE=none`. The worker came up, passed
`/health`, and failed every job on the metadata-server SSL handshake for an hour. The
backend deliberately retries the *primary* on infra errors (only fallbacks get demoted), so
nothing broke the loop until a manual `systemctl restart`. Lessons:

- **Put critical config in code, not only in the deploy script.** `GCE_METADATA_MTLS_MODE`
  is now defaulted in `gce_encoding/main.py`, so every boot path (GCS startup, image
  fallback, a hand-run uvicorn) gets it.
- **Fail closed and let the supervisor retry.** Missing API key or no GCP credentials →
  refuse to start; systemd (`Restart=always`) re-runs the bootstrap, which works once the
  network is up. Gate this on "really a worker VM" (`INVOCATION_ID` **and**
  `/opt/encoding-worker/bootstrap.sh`), because CI runners can be systemd services too.
- **"Bounded retry on the primary" needs a bound.** The backend now logs primary infra
  failures at ERROR, and the worker restarts itself, so the retry loop can't run silently.
- **Worker app logs only reach the serial console**, not Cloud Logging. Check
  `get-serial-port-output` first when the worker misbehaves.


## Match keys must be Unicode-aware, and an empty key never matches (2026-10-12, v0.268.4)

`normalize_for_match` (used for community-version lookup, request-board dedup, KaraokeHunt
dedup, and the match judge) filtered with `[^0-9a-z\s]`, which erased every non-Latin
character. All Cyrillic/CJK/Arabic/etc. songs normalized to `""`, so "Луна - Золотые
Лепестки" showed "A karaoke version already exists" with 166 unrelated community versions
(e.g. "从灵乐队 - 永活盼望"). Lessons:

- **Never use `a-z` for "alphanumeric".** Keep Unicode letters, digits, whitespace *and
  combining marks* (`unicodedata.category(c)[0] == "M"`); everything else becomes a space.
  Regex `\w` is not enough — it drops marks, so Hindi "गति" collided with "गत".
- **Fold diacritics only where they are accents** (Latin/Greek/Cyrillic bases). Japanese
  dakuten and Indic vowel signs are combining marks too, and dropping them merges
  different words.
- **Treat an empty normalized key as "no key".** The community index skips such rows
  and lookups return no match, so punctuation-only input can't collide either.
- **Check a real index for oversized buckets.** One `'\x1f'` key with 166 tracks was
  the giveaway; the largest legitimate bucket has 5.


## Moving Nomad to its own Cloudflare account, then adopting it into Pulumi (2026-10-14/15)

All Nomad zones, Workers, Pages, tunnels and Access apps moved from Andrew's personal Cloudflare
account to the "Nomad Karaoke" account with no downtime, then 130 resources were adopted into
`infrastructure/cloudflare/` (#1147, #1148, #1150). Lessons:

- **Cloudflare Registrar domains move with "Move to another account"**, approved in the new
  account's Action Center. No zone settings carry over, so build the new (pending) zone first.
  Cloudflare then switches nameservers itself, which took 1–5 min for .com/.cc. A registry
  maintenance window can stall it for hours (kjtip.me, .me).
- **Pre-validate the edge cert.** The new zone's cert packs give `_acme-challenge` TXT values. Add
  them to the *old*, still-live zone and `*.nomadkaraoke.com` is issued before the flip, so there
  is no TLS gap.
- **A tunnel and an Access app can only serve hostnames in their own account.** Run a second
  cloudflared connector for the new account's tunnel alongside the old one, so the flip is
  seamless. Create Access apps **before** their tunnel DNS records, or the host is briefly open.
  Access apps can't be created on a pending zone.
- **`*.pages.dev` names are globally unique.** Recreated projects got suffixes
  (`karaoke-gen-9k4`, `karaoke-gen-tenant-x0h`), so anything deriving the target from the
  project name breaks. That's why `TENANT_PAGES_TARGET` exists.
- **Zones added in the dashboard import "scanned" records** pointing at Cloudflare anycast IPs
  (104.21.x / 172.67.x). Delete them or you get error 1000.
- **Re-pointing a Pulumi stack to a new Cloudflare account:** `pulumi state delete` the old
  resources *and the stale default provider*, then `pulumi import` from the new zone.
  Otherwise the import reuses the old provider's credentials and gets 403s.
- **pulumi-cloudflare 6.22.1 drops `false` values** in codegen and refresh. `set_config bic:false`
  makes every refresh fail, so that ruleset stays dashboard-managed. Set `support_subaddress=False`
  explicitly on `EmailRoutingSettings`, or every preview shows a no-op update. Post-import
  "updates" with no property diff were one-time state settlements, verified as no-ops against
  live snapshots.
- **Reusable Access policies default to a 24h session.** Pin `session_duration` to the app's.

## Two "recommended" instrumentals disagreed on 15% of jobs (2026-10-16, v0.276.2)

`backing_vocals_analysis.recommended_selection` came from the original `AudioAnalyzer` rule (keep
only if >20% audible or a segment above −20 dB). The finish modal preferred the 3-stem scorer
(`score_backing`), which keeps any audible backing that isn't lead bleed, noise, or the lead
itself. For 0.5–20% audible with no loud segment they split: 59 of 389 jobs (Jul–Oct). Job
58555663 showed "✓ recommended: with backing" in the modal while the instrumental screens said
clean. Where they split, the admin/Andrew accounts kept backing 14 of 18 times (the scorer's call). Customer picks
lean clean regardless (38% clean even when both signals say keep), so they're poor ground truth.
The analyzer rule also said "keep" on 5 jobs where the scorer had flagged the backing stem as the lead.
Fix: one `unified_backing_recommendation`, applied when written and when served. Lesson: when
a new decider replaces a heuristic, re-point every consumer of the old field, not just the new UI.

## Requests board: claims outlived votes, and "auto-select" silently meant result #0 (2026-10-26, v0.285.0)

A user got two community picks they didn't ask for / that had the wrong
audio. Root causes: (1) the YouTube bot added requests with a placeholder submitter that the first
up-voter "claimed", but the claim was never released when the single daily vote moved elsewhere,
so a 0-vote request with a stale owner stayed pickable (`vote_count >= 0`); (2) the daily pick
called `select_best`, which with remote flacfetch results raised ("'dict' object has no attribute
'quality'") and fell back to result #0 — logged only as a WARNING on 7 days since 10 Oct.
Fixes: every request must belong to a real user email (bot no longer creates requests),
last-up-vote removal deletes the request after a confirmation, the picker needs a live backer,
and unattended audio is chosen only on an exact artist+title match else the owner chooses.
Lessons: a "fallback to first item" in an unattended path hides a broken ranker — fail to a
human instead; and a denormalised claim (who owns this) needs releasing wherever the thing that
justified it (the vote) can change.

## Reference-lyrics length cap counted blank lines (2026-10-27, v0.285.2)

`BaseLyricsProvider.MAX_LYRICS_LENGTH` (3000, a guard against screenplays/articles) was measured on
raw text. The Genius RapidAPI path turns every `<br>\n` into `\n\n`, so an ordinary ~4-minute song
measured ~4,300 chars and was silently cut after the second verse (job 258ba59b; Lrclib/Musixmatch
were cut the same way at 2,975 bytes). The only symptom was a WARNING log and a review screen with no
reference for the last verse, so auto-correction quietly did nothing there. Fix: blank lines no longer
count and the cap is 15,000. Lesson: a safety cap must be measured on the same representation as the
threat it guards against, and a cap that truncates silently should be generous or fail loudly. Never
repair an affected in-progress job with `add-lyrics`/`search-lyrics`: the frontend replaces its whole
working data with the server's pre-edit rerun, discarding the reviewer's edits.

## The auto-approval "second chance" almost never ran: users opened review first (2026-10-29, v0.287.0)

Lyrics finish ~2-3 min before stem separation, so the screens worker usually
scores a job before its stems exist. The design was: open review anyway, and
let the audio worker re-score and auto-complete once stems land. In prod
(2026-08-31..10-29) that re-score hit `wrong_status` on about a third of
jobs, because people opened the review link within 15-40 s of AWAITING_REVIEW
(IN_REVIEW). Those jobs never got a backing verdict, and 7 lyrics-auto jobs
went to a human anyway.

Fix (`backend/services/auto_approval/review_gate.py`): when the text verdict
is AUTO and the only blocker is `audio_incomplete`, the screens worker keeps
the job in GENERATING_SCREENS with `state_data.auto_review_waiting_for_stems`
(no review link, no notification). The flag is claimed atomically, by the
audio worker after stems land, by the screens worker itself if stems landed
while it was parking, or by recover_stuck_jobs after 20 min. The claimant
re-scores (`trigger="audio_hold"`) and either auto-completes or opens review
exactly like the old path. Kill switch: `AUTO_APPROVAL_AUDIO_HOLD_ENABLED`.

Lesson: an async "second chance" that only runs when no human has touched the
job will lose that race to a fast human. Hold the human-facing state until the
automatic decision is final, rather than racing it.

## Character limits don't stop libass wrapping a line into the row below (2026-11-09, v0.295.1)

NOMAD-1779 shipped with two lyric lines drawn on top of each other near the end. The lines
("Mm- mm- mm, mm- …") passed the 40-character `max_line_length` but are made of wide glyphs:
~3890px on the 3840px frame. libass wraps an over-wide event by itself, and since rows are
exactly one line-height apart, the wrapped half lands on the next row's lyrics.

- `SubtitlesGenerator.generate_ass` now measures every line in the style font (via
  `LyricsLine._measure_text`, which scales fonts the way libass does, see `ass_font_scale`)
  and splits any line wider than `MAX_LINE_WIDTH_FRACTION` (94%) of the frame at a word
  boundary (`SegmentResizer.split_to_width`, prefers phrase-ending punctuation). It applies to
  every ASS render: main, portrait, theme previews.
- PIL font size ≠ libass font size: libass sizes by ascender+descender, so Avenir Next Bold
  at 250 draws ~0.73× as wide as `ImageFont.truetype(path, 250)`. Measure through
  `_measure_text`, never raw PIL.
- Scope at the time: 1 of 309 completed jobs since 2026-09-10 had an overlap; 4 more had a
  line that wrapped into an empty row.
- `tests/unit/lyrics_transcriber/output/test_line_width_split.py` renders with real libass and
  asserts each lyric event draws exactly one row.

### YouTube's uploads playlist is not a complete list of the channel (2026-11-14)
`playlistItems.list` on the channel's `UU…` uploads playlist returned 1914 items with 11 duplicates, and left out
public videos for weeks at a time (five 2023 This Is Me Smiling videos missed the whole Oct 22 description cycle,
and the backfill reported "complete" without them). Anything that must touch every video should keep a persistent
set of seen IDs and look them up directly with `videos.list` (1 unit per 50 IDs), as the description backfill does
(`youtube_backfill.enumerate_channel` + Firestore `youtube_backfill/known_video_ids`).
