"""Pure-Python word-link projection and toggle helpers shared by transcripts."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.learning.sentences import SavedSentence, _unspaced_edge
from polyglotic_desktop.core.listening.display import (
    LinkDetail,
    LinkedWords,
    WordLinks,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LINKS_WHEN_ON, learning_view


def effective_word_links(look: CaptionLook) -> WordLinks:
    """How ``look`` shows ordinary paired word links."""
    return (
        WordLinks.OFF if look.word_link_coverage is LinkChoice.OFF else look.word_links
    )


def word_links_active(look: CaptionLook) -> bool:
    """Whether ``look`` has ordinary paired word links enabled."""
    return effective_word_links(look) in (WordLinks.COLOURS, WordLinks.ARROWS)


def remembered_word_links(look: CaptionLook, current: WordLinks) -> WordLinks:
    """Remember the active link style so re-enabling restores it."""
    if look.word_links is not WordLinks.OFF:
        return look.word_links
    return current


def toggled_links_look(
    look: CaptionLook,
    on: bool,
    preferred: WordLinks = LINKS_WHEN_ON,
    before: CaptionLook | None = None,
) -> tuple[CaptionLook, WordLinks, CaptionLook | None]:
    """Toggle word links on ``look`` using the caption window's learning_view rules."""
    if on == (look.word_links is not WordLinks.OFF):
        return look, remembered_word_links(look, preferred), before
    saved_before = look if on else before
    updated = learning_view(look, on, preferred, (), saved_before)
    next_preferred = remembered_word_links(updated, preferred)
    return updated, next_preferred, saved_before if on else None


def _valid_span(value: object, limit: int) -> tuple[int, int] | None:
    if isinstance(value, list) and len(value) == 2:
        start, end = value
        if type(start) is int and type(end) is int and 0 <= start < end <= limit:
            return start, end
    return None


def _json_entries(raw: str) -> Iterator[tuple[int, dict[str, object]]]:
    try:
        entries = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return
    if isinstance(entries, list):
        for index, entry in enumerate(entries):
            if isinstance(entry, dict):
                yield index, entry


def json_link_spans(
    original: str,
    translation: str,
    raw: str,
    detail: LinkDetail = LinkDetail.MOST,
) -> tuple[tuple[LinkedWords, ...], tuple[LinkedWords, ...]]:
    """Decode validated word links from a SessionLine's ``links_json``."""
    if not raw or not original or not translation:
        return (), ()
    orig_links: list[LinkedWords] = []
    trans_links: list[LinkedWords] = []
    for index, entry in _json_entries(raw):
        a = _valid_span(entry.get("original"), len(original))
        b = _valid_span(entry.get("translation"), len(translation))
        key = entry.get("key", True)
        if a is None or b is None or type(key) is not bool:
            continue
        if key or detail is LinkDetail.MOST:
            orig_links.append(LinkedWords(*a, index, key))
            trans_links.append(LinkedWords(*b, index, key))
    return tuple(orig_links), tuple(trans_links)


def _part_offsets(pieces: Sequence[str]) -> list[tuple[int, int]]:
    """Return ``(joined_start, leading_trim)`` for each part joined by ``_join_parts``."""
    out = ""
    offsets: list[tuple[int, int]] = []
    for raw in pieces:
        stripped = raw.strip()
        if not stripped:
            offsets.append((len(out), 0))
            continue
        lead = len(raw) - len(raw.lstrip())
        if out and not (_unspaced_edge(out[-1]) or _unspaced_edge(stripped[0])):
            out += " "
        offsets.append((len(out), lead))
        out += stripped
    return offsets


def sentence_link_spans(
    sentence: SavedSentence,
    detail: LinkDetail = LinkDetail.MOST,
) -> tuple[tuple[LinkedWords, ...], tuple[LinkedWords, ...]]:
    """Project a saved sentence's clause links onto its displayed text."""
    if sentence.edited or not sentence.original or not sentence.translation:
        return (), ()
    if not sentence.parts or not any(part.links for part in sentence.parts):
        return (), ()
    orig_offsets = _part_offsets([part.original for part in sentence.parts])
    trans_offsets = _part_offsets([part.translation for part in sentence.parts])
    orig_len = len(sentence.original)
    trans_len = len(sentence.translation)
    orig_links: list[LinkedWords] = []
    trans_links: list[LinkedWords] = []
    next_id = 0
    for part, (o_base, o_lead), (t_base, t_lead) in zip(
        sentence.parts, orig_offsets, trans_offsets, strict=True
    ):
        for link in part.links:
            if not (link.key or detail is LinkDetail.MOST):
                continue
            oa = o_base + link.original[0] - o_lead
            ob = o_base + link.original[1] - o_lead
            ta = t_base + link.translation[0] - t_lead
            tb = t_base + link.translation[1] - t_lead
            if 0 <= oa < ob <= orig_len and 0 <= ta < tb <= trans_len:
                orig_links.append(LinkedWords(oa, ob, next_id, link.key))
                trans_links.append(LinkedWords(ta, tb, next_id, link.key))
                next_id += 1
    return tuple(orig_links), tuple(trans_links)


def sentence_links_json(sentence: SavedSentence) -> str:
    """Serialize a saved sentence's projected links for archive-shaped views."""
    orig_links, trans_links = sentence_link_spans(sentence, LinkDetail.MOST)
    if not orig_links:
        return "[]"
    by_id = {link.link: link for link in trans_links}
    payload = [
        {
            "original": [link.start, link.end],
            "translation": [other.start, other.end],
            "key": link.key,
        }
        for link in orig_links
        if (other := by_id.get(link.link)) is not None
    ]
    return json.dumps(payload, separators=(",", ":"))


def linked_translation_spans(
    original_links: Sequence[LinkedWords],
    translation_links: Sequence[LinkedWords],
    spoken_span: tuple[int, int] | None,
) -> tuple[tuple[int, int], ...]:
    """Return translation spans linked to an active karaoke ``spoken_span``."""
    if spoken_span is None or not original_links or not translation_links:
        return ()
    start, end = spoken_span
    matched = {
        link.link for link in original_links if link.start < end and start < link.end
    }
    if not matched:
        return ()
    return tuple(
        (link.start, link.end) for link in translation_links if link.link in matched
    )
