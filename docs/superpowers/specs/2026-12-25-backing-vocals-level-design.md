# Backing vocals level, chosen by the reviewer — design (2026-12-25)

## Intent
Backing vocals were mixed into the "with backing" instrumentals at their natural level, which often sounds too
loud for karaoke. One fixed reduction can't suit every song, so whoever reviews the job sets the level, hearing
the result live while dragging. Jobs nobody reviews use a default.

## Decisions (Andrew)
- The level control sits in the same chooser as "backing vocals" / "reduced backing vocals": the finish modal
  and the full instrumental screen.
- Audible backing vocals do NOT force a human review (that would end auto-approval for most songs).
  Auto-approved jobs, and clients that don't send a level, use the default: 70% of the natural level.

## How it works (builder's calls)
- **Level** = gain on the backing-vocals stem relative to the natural mix (1.0 = what "with backing" sounded like
  before). Range 0–150%, default 70%. Stored as `state_data.backing_vocals_level` whenever a with-backing or
  reduced-backing selection is saved (review complete, select-instrumental, auto-approval). Jobs approved before
  this change have no level and render exactly as before.
- **Natural ratio.** The stored clean instrumental was peak-normalized after the +BV mix was made, the backing stem
  wasn't, so "natural" is a per-song ratio r: a least-squares fit of the stored +BV mix against clean and backing
  (`mix ≈ a·clean + b·backing`, r = b/a). Works for old jobs too. Computed from the review OGG transcodes on first
  use, cached in `state_data.backing_mix_ratios[source]`.
- **Final audio.** Before encoding, the video worker mixes `clean + level·r·backing` (float, peak-normalized like
  every other stem) into `stems/custom_instrumental.flac` and switches the selection to `custom`; the encoder,
  storage retention (custom is kept) and re-renders already handle that file, so none of them change. A level of
  exactly 100% keeps the original stem. Mute-region custom instrumentals take the level too.
- **Live preview.** The browser plays the clean instrumental and the backing-only stem side by side
  (two synced `<audio>` elements, backing volume = level·r), so dragging changes the mix immediately.
  New `GET /api/review/{job}/backing-mix` returns the ratios and backing-only audio URLs; the review hot path is
  untouched.

## Not in scope
- nomad-mobile's review (it keeps working; its jobs get the default level).
- iOS Safari ignores `<audio>.volume`, so the live preview there can't change level (the saved level still applies).
