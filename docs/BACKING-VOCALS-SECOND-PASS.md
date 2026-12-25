# Second pass over the backing vocals

Separation is unpredictable on songs with several voices. The first pass can leave a singer in the backing-vocals
stem; running the karaoke model again on that stem sometimes takes the voice out, and sometimes takes out harmonies
worth keeping. We never claim to know which (or how many singers there are): the reviewer hears both and chooses.

## How it works

1. **GPU audio worker** (`AudioProcessor._second_pass`): after the normal separation and before normalization, runs
   `mel_band_roformer_karaoke_becruily.ckpt` (already in the GPU image) on `backing_vocals`. Skipped when there is under
   5 s of audible backing. A failure is logged and the job carries on without the extra version.
2. `compare_second_pass` (`karaoke_gen/instrumental_review/second_pass.py`) measures what was removed
   (100 ms windows above -40 dB), stored in `state_data.second_pass`:
   - `removed_something`, 5 s or more: the stems `backing_vocals_reduced` and `instrumental_reduced_backing` are saved
     and both versions are offered in review.
   - `needs_review`, at least 75% of the audible backing as well: the scorer (0.7.0) sends the job to a human.
3. **Review:** selection id `reduced_backing`, in the finish modal and the instrumental screen, each version with its own
   waveform (`/waveform-data?source=reduced_backing`). Mute regions belong to the version they were marked on.
4. **Encode:** `backend/utils/instrumental_stems.py` maps selections to stems. Use it; don't write another
   `"clean" else "with_backing"`. The encoder rejects selections it doesn't know.

Re-creating purged stems for a video that uses the reduced version always runs the pass and fails if it can't
(`second_pass_required`), so a re-render never swaps the instrumental.

## Why these thresholds (2026-12-24, 48 recent production songs with real backing vocals)

| Second pass removed | Songs of 48 | Of the 9 auto-approved |
|---|---|---|
| 5 s or more | 37 | 8 |
| ... and half the audible backing | 13 | 6 |
| ... and three quarters | 6 | 4 |

Most songs lose something, so forcing a review at 5 s would have ended automatic approval for songs with backing
vocals. Andrew chose three quarters. The separate second-lead check (`backing_may_be_second_lead`) still applies.
Reviewers of the 13 songs that lost half or more had kept the full backing 11 times, but were never offered the reduced one.

## Tried and dropped

- **Male/female split, then the karaoke model on each half:** sounded about the same on a male/female duet (Andrew could
  not pick a winner) and left the second singer in on a male/male one.
- **Keeping only stereo-wide content:** too weak (4.2 dB against an approved mix, from 0.7 dB untouched).
- The second pass does not always work: on one female/female duet it removed nothing.
