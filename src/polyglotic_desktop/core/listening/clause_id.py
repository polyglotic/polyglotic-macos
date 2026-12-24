"""Parse and unwrap length-prefixed clause caption handles (`~c...`)."""

from __future__ import annotations

from polyglotic_desktop.core.listening.timing import CaptionId

CLAUSE_PREFIX = "~c"


def parse_clause_handle(caption_id: str) -> tuple[str, CaptionId, int, int] | None:
    """Parse a `~c` clause handle into `(source, parent_id, generation, ordinal)`.

    Returns None when `caption_id` is not a well-formed clause handle.
    """
    if not caption_id.startswith(CLAUSE_PREFIX):
        return None
    pos = len(CLAUSE_PREFIX)
    end = len(caption_id)
    fields: list[str] = []
    for _ in range(4):
        colon = caption_id.find(":", pos)
        if colon <= pos:
            return None
        length_text = caption_id[pos:colon]
        if not (length_text.isascii() and length_text.isdigit()):
            return None
        length = int(length_text)
        start = colon + 1
        stop = start + length
        if stop > end:
            return None
        fields.append(caption_id[start:stop])
        pos = stop
    if (
        pos != end
        or not (fields[2].isascii() and fields[2].isdigit())
        or not (fields[3].isascii() and fields[3].isdigit())
    ):
        return None
    return fields[0], CaptionId(fields[1]), int(fields[2]), int(fields[3])


def parent_caption_id(caption_id: CaptionId | str) -> CaptionId:
    """Return the canonical parent caption ID for a clause handle or plain ID."""
    parsed = parse_clause_handle(caption_id)
    return parsed[1] if parsed is not None else CaptionId(caption_id)
