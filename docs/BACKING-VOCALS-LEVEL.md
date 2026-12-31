# Backing vocals level

Backing vocals used to go into the "with backing" instrumentals at their natural level, which is often too loud for
karaoke. Now whoever reviews a job sets the level, hearing the result live, and jobs nobody reviews get 70%.

## What the reviewer sees

- **Finish modal** (end of lyrics review): with "backing vocals" or "reduced backing vocals" chosen, a
  "Backing vocals volume" slider appears under the choices (0–150%, starts at 70%). The video preview plays the
  mix at that level as you drag.
- **Instrumental screen** ("Advanced"): the same slider in the selection panel. Playing either backing mix plays it
  at the slider's level. A mute-region custom mix is built at the current level; moving the slider afterwards
  discards it (press "Create custom" again), as editing a region does.

## How it works

| Piece | Where |
|---|---|
| Level saved with the selection (`state_data.backing_vocals_level`, 1.0 = natural, None for clean/custom) | `backend/services/backing_mix_service.save_selection_level`: review complete, `complete-review`, `select-instrumental`, auto-approval |
| Default 0.7, range 0–1.5 | `karaoke_gen/instrumental_review/backing_mix.py` |
| Natural ratio per backing version (`state_data.backing_mix_ratios`) | `get_backing_ratios`: least-squares fit of the stored +BV mix against the clean and backing stems, from the review OGGs, cached. The audio is streamed from ffmpeg through running sums (`MixFit`), so memory doesn't depend on song length, and one fit runs at a time per instance |
| Preview info | `GET /api/review/{job_id}/backing-mix`; backing-only audio through `/instrumental-audio/backing_vocals[_reduced]` |
| Live preview | `frontend/hooks/useBackingMixPreview.ts`: clean stem + slaved backing-only `<audio>` at `level × ratio` |
| Final audio | `materialize_backing_level`, run by the video worker after the stems-ready check |

**Why a ratio.** Separation mixes clean + backing into the +BV stem, then peak-normalizes the clean and +BV stems on
their own. The backing stem is not normalized, so the natural mix is `clean + ratio × backing` with a different
ratio per song (about 1–2 on real songs). Fitting it from the stored stems works for old jobs too. Measured on
synthetic stems built exactly like separation: the FLAC fit is exact, the Opus fit is within 0.6% (0.05 dB).

**Final audio.** For a with-backing or reduced-backing selection with a level other than 100%, the video worker
mixes `clean + level × ratio × backing` in float, peak-normalizes it like every other stem, writes
`stems/custom_instrumental.flac`, records `state_data.backing_vocals_mix = {source, level, ratio}` and switches
the selection to `custom`. The encoder (which now prefers `stems/custom_instrumental.flac` over an uploaded
source file), storage retention (custom instrumentals are kept) and re-renders already handle `custom`. If the
mix fails, including when there is no ratio, the encode carries on with the natural stem and logs an ERROR.

**A generated mix is not the user's instrumental.** `backing_vocals_mix.generated = True` marks the pipeline's
mix. `has_custom_instrumental` ignores it (otherwise auto-approval after a restart would ship the old mix as if
the user had supplied it), an upload clears the record, and a mute-region edit records it without `generated`.
When stems are separated again, `forget_mix_for_new_stems` drops the cached ratios and any generated mix, and a
`custom` selection that pointed at it goes back to its backing version so the next render mixes the new stems.
Code that needs the backing version behind a `custom` selection uses `backing_source_of` (reduced-stem delivery,
re-separation's second pass); analytics should too.

**Checking a job.** `GET /api/admin/jobs/{job_id}/backing-mix-check` (admin) returns the saved level, the mix
record and `measured_level`: the level actually in `stems/custom_instrumental`, fitted against the clean and backing
stems (1 = natural; mute regions bias it low).

**Tests that exercise it.** The daily production E2E (`happy-path-real-user`) chooses backing vocals at 50% (finish
modal or instrumental screen), checks the live preview's volumes, and after completion requires a generated mix with
`measured_level` within 0.05 of 0.5 (`e2e/helpers/backing-level.ts`). The local-stack `reduced-backing` journey does
the same with fake stems; its fake video worker runs the real `materialize_backing_level`.

**Unchanged.** Jobs approved before this (no `backing_vocals_level`) render exactly as before. Clients that don't
send a level (nomad-mobile, the CLI, tenant flows) get 70%.

**Limits.** iOS Safari ignores `<audio>.volume`, so its live preview can't change the level; the saved level still
applies. With no ratio (silent backing, missing +BV stem, failed fit) mixes fall back to 1:1.
