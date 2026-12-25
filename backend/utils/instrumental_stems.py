"""The instrumentals a reviewer can pick, and the separated stem behind each one."""
from typing import Optional

REDUCED_BACKING = "reduced_backing"

# Selection id (state_data.instrumental_selection, review option id) -> file_urls.stems key.
# The reduced stem's name must not contain "instrumental_with_backing": the encoder finds
# the with-backing stem with the glob "*instrumental_with_backing*.flac".
STEM_KEY_BY_SELECTION = {
    "clean": "instrumental_clean",
    "with_backing": "instrumental_with_backing",
    REDUCED_BACKING: "instrumental_reduced_backing",
}

# The backing-vocals-only stem heard in each selection that has backing vocals.
BACKING_VOCALS_KEY_BY_SELECTION = {
    "with_backing": "backing_vocals",
    REDUCED_BACKING: "backing_vocals_reduced",
}

# Every value a client may submit ("custom" uses an uploaded or edited file, not a stem).
VALID_SELECTIONS = [*STEM_KEY_BY_SELECTION, "custom"]


def stem_key_for_selection(selection: Optional[str]) -> Optional[str]:
    """``file_urls.stems`` key for a separated-stem selection, None for "custom"/unknown."""
    return STEM_KEY_BY_SELECTION.get(selection or "")


def local_suffix_for_selection(selection: Optional[str]) -> str:
    """The "X" in the local working copy's name, "{base} (Instrumental X).flac"."""
    return {"clean": "Clean", REDUCED_BACKING: "Reduced Backing"}.get(selection or "", "Backing")
