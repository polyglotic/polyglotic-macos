"""A viewer's visible page in final, logical widget coordinates."""

from dataclasses import dataclass

from polyglotic_desktop.ui_next.views.captions import Line


@dataclass(frozen=True, slots=True)
class Block[T]:
    """One text origin and its visible height. A heading precedes that origin."""

    line: Line
    x: float
    y: float
    height: float
    resource: T
    prefix: float = 0.0
    opacity: float = 1.0
    raw_key: int | None = None
    """Source-local key when a combined viewer assigns its own display keys."""


@dataclass(frozen=True, slots=True)
class StreamFrame[T]:
    blocks: tuple[Block[T], ...]
    top: float
    foot: float
    width: float
    offset: float
    """Remaining travel for edge fades. The viewport already moved the origins."""

    @classmethod
    def submit(
        cls,
        blocks: tuple[Block[T], ...],
        *,
        top: float,
        foot: float,
        width: float = 0,
        offset: float = 0,
    ) -> "StreamFrame[T]":
        # A join may share a page with departing rows. Keep its own reused key.
        retired = {(b.line.source, key): b for b in blocks for key in b.line.replaces}
        if retired:
            blocks = tuple(
                b
                for b in blocks
                if retired.get(
                    (b.line.source, b.line.key if b.raw_key is None else b.raw_key), b
                )
                is b
            )
        return cls(blocks, top, foot, width, offset)

    def can_patch(self, candidate: "StreamFrame[T]") -> bool:
        """A local highlight can reuse the page only if all its text still fits."""
        return self == candidate
