"""Did a second karaoke pass over the backing-vocals stem take anything out?

Separation is unpredictable: in songs with several voices the first pass can leave a
singer in the backing stem. Running the karaoke model again on that stem sometimes
removes that voice, sometimes removes harmonies worth keeping, and on most songs with
ordinary backing vocals changes little. Nothing here decides which result is better, or how
many singers there are. It only measures how much the second pass removed, so the
reviewer can be offered both versions when they really differ.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import Optional

from .stem_comparison import _median, _rms_db_envelope, _round_opt

logger = logging.getLogger(__name__)

# The removed layer must be audible for this long before the two versions count as
# different (see docs/BACKING-VOCALS-SECOND-PASS.md for the calibration).
MIN_REMOVED_SECONDS = 5.0
# ...and when it held at least this share of the audible backing, a human must choose. Most
# songs lose a little in the second pass, so a lower bar would end automatic approval.
REVIEW_REMOVED_FRACTION = 0.75


@dataclass
class SecondPassComparison:
    """JSON-serializable via ``to_dict`` for ``state_data`` storage."""

    window_ms: int = 100
    silence_threshold_db: float = -40.0
    backing_audible_seconds: float = 0.0
    removed_audible_seconds: float = 0.0
    kept_audible_seconds: float = 0.0
    removed_median_db: Optional[float] = None
    kept_median_db: Optional[float] = None
    # Removed audible time as a share of the backing's audible time (0..1).
    removed_fraction: float = 0.0
    # Enough was removed to offer both versions to the reviewer.
    removed_something: bool = False
    # So much was removed that the job shouldn't be approved without a human choosing.
    needs_review: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def compare_second_pass(
    backing_path: str,
    removed_path: str,
    kept_path: str,
    *,
    silence_threshold_db: float = -40.0,
    window_ms: int = 100,
) -> SecondPassComparison:
    """Compare the first-pass backing stem with what the second pass removed and kept.

    Raises on unreadable files: the caller treats any failure as "no second pass".
    """

    def audible(path: str) -> list:
        return [db for db in _rms_db_envelope(path, window_ms) if db > silence_threshold_db]

    backing, removed, kept = audible(backing_path), audible(removed_path), audible(kept_path)
    seconds = window_ms / 1000.0
    removed_seconds = round(len(removed) * seconds, 1)
    removed_fraction = min(1.0, len(removed) / len(backing)) if backing else 0.0
    removed_something = removed_seconds >= MIN_REMOVED_SECONDS
    return SecondPassComparison(
        window_ms=window_ms,
        silence_threshold_db=silence_threshold_db,
        backing_audible_seconds=round(len(backing) * seconds, 1),
        removed_audible_seconds=removed_seconds,
        kept_audible_seconds=round(len(kept) * seconds, 1),
        removed_median_db=_round_opt(_median(removed)),
        kept_median_db=_round_opt(_median(kept)),
        removed_fraction=round(removed_fraction, 3),
        removed_something=removed_something,
        needs_review=removed_something and removed_fraction >= REVIEW_REMOVED_FRACTION,
    )
