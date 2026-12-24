"""Project one window's choices onto its caption lines, layout and marks.

The window owns the settings and publishes each change after applying it.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from PySide6.QtGui import QColor

from polyglotic_desktop.core.listening.display import DisplayOptions, LanguageLabel
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next.caption.appearance import (
    caption_style,
    look_ink,
    marks_panel,
)
from polyglotic_desktop.ui_next.caption.canvas import (
    LABEL_CONTRAST,
    Canvas,
    shown_links,
)
from polyglotic_desktop.ui_next.caption.view_menu import LocalView
from polyglotic_desktop.ui_next.caption.wording import spoken_in
from polyglotic_desktop.ui_next.caption_delay import delay_text
from polyglotic_desktop.ui_next.render import reading_lines
from polyglotic_desktop.ui_next.render.caption_layout import (
    CaptionLayout,
    CaptionStyle,
    Ink,
)
from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks
from polyglotic_desktop.ui_next.views.caption_window import (
    TRANSLATION_SIZES,
    CaptionLook,
    LineChoices,
    WindowChoices,
    stepped,
    stepped_translation,
)
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_TEXT_SIZES,
    CAPTION_WINDOW_LINES,
    CaptionLines,
    Labels,
    LineDisplay,
)
from polyglotic_desktop.ui_next.views.contrast import readable_on
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplay

if TYPE_CHECKING:
    from PySide6.QtCore import SignalInstance
    from PySide6.QtGui import QAction

    from polyglotic_desktop.core.lexicon.readings import Readings
    from polyglotic_desktop.core.listening.captions import Language
    from polyglotic_desktop.core.listening.display import JapaneseReading
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.core.shared import EntryId
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow


class _Settings(Protocol):
    source: SourceId
    mic: SourceId | None
    choices: WindowChoices
    look: CaptionLook
    local_view: LocalView
    second_languages: Mapping[Language, Language]


class _Layout(_Settings, Protocol):
    canvas: Canvas
    line_choices: LineChoices
    language_sizes: dict[Language, float] | None
    _presentation: PresentationController


class PresentationController:
    """Owns reading-source and sticky size-language state for one `CaptionWindow`."""

    def __init__(self, window: CaptionWindow, learner: Learner | None) -> None:
        self.window = window
        self.readings: Callable[[bool, bool, JapaneseReading], Readings] | None = (
            reading_lines.sources(learner) if learner else None
        )
        self.size_languages_cache: tuple[Language, ...] = ()
        self.last_heard_language: Language | None = None
        self.last_heard_at: float | None = None

    def engine(self, wanted: CaptionStyle) -> CaptionLayout:
        w = self.window
        found = (
            self.readings(
                wanted.reading_past, wanted.respelling_past, wanted.japanese_reading
            )
            if self.readings
            else None
        )
        return CaptionLayout(wanted, lines_kept=w.canvas.view.keep, readings=found)

    def initial_layout(self) -> None:
        w = self.window
        initial = caption_style(
            w.local_view.look, w.choices.translation_size, mine_only(w)
        )
        w.canvas.engine = self.engine(initial)
        w.canvas.ink = ink(w.local_view.look)

    def update_layout(self) -> None:
        wanted = style(self.window)
        if wanted != self.window.canvas.engine.style:
            self.window.canvas.engine = self.engine(wanted)

    def refresh_line_layout(self) -> None:
        self.update_layout()
        self.window._refresh()

    def dictionary_ready(self, refresh: Callable[[], None]) -> None:
        canvas = self.window.canvas
        if canvas.engine.style.reading_lines and self.readings is not None:
            canvas.engine = self.engine(canvas.engine.style)
            refresh()
        canvas.update()

    def learning_changed(
        self, marks: CaptionMarks, what: str, refresh: Callable[[], None]
    ) -> None:
        if marks.learning_changed(what):
            canvas = self.window.canvas
            if canvas.engine.style.follows_known:
                # A word becoming known can remove its reading line.
                canvas.engine = self.engine(canvas.engine.style)
                refresh()
            canvas.update()


class _Sizes(Protocol):
    choices: WindowChoices
    language_sizes: dict[Language, float] | None

    def size_languages(self) -> tuple[Language, ...]: ...


class _SizeDisplay(_Sizes, Protocol):
    _presentation: PresentationController

    @property
    def size_languages_changed(self) -> SignalInstance: ...
    def heard_language(self) -> Language | None: ...


class _SizeControls(_Sizes, Protocol):
    @property
    def view(self) -> CaptionLines: ...
    @property
    def language_size_wanted(self) -> SignalInstance: ...
    def set_text_size(self, size: float) -> None: ...
    def set_translation_size(self, size: float) -> None: ...


class _LanguageControls(Protocol):
    choices: WindowChoices
    save_preset_language: Callable[[str, str], None] | None

    def set_spoken_language(self, code: str | None) -> None: ...
    def set_language(self, code: str) -> None: ...


def sources(window: _Settings) -> tuple[SourceId, ...]:
    if window.choices.show_mic and window.mic is not None:
        return (window.source, window.mic)
    return (window.source,)


def second(window: _Settings) -> Language | None:
    target = window.choices.target
    return window.second_languages.get(target) if target else None


def mine_only(window: _Settings) -> bool:
    """Whether the window captions the mic alone."""
    return bool(window.mic) and window.source == window.mic


def options(look: CaptionLook) -> DisplayOptions:
    return DisplayOptions(
        look.show_original,
        shown_links(look),
        look.link_detail,
        preview=look.preview,
        trail=True,
    )


def new_view(window: _Settings) -> CaptionLines:
    choices = window.choices
    mic = window.mic
    view = CaptionLines(
        sources(window),
        choices.target,
        keep=CAPTION_WINDOW_LINES,
        second=second(window),
        options=options(window.local_view.look),
        yours=(mic,) if mic else (),
        text_size=choices.text_size,
        sizes=CAPTION_TEXT_SIZES,
    )
    view.set_models(True)
    return view


def source_labels(
    window: _Settings,
    labels: Mapping[SourceId, SourceLabel],
    you: str,
    previous: Labels,
) -> Labels:
    mic = labels.get(window.mic) if window.mic else None
    return Labels(
        dict(labels),
        you=mic or SourceLabel(you, previous.you.color),
        language_once=True,
    )


def configure_view(window: _Layout, labels: Labels, respoken: str) -> None:
    # Source colours chosen for dark panels also need to work on cream.
    panel = window.look.background

    def readable(label: SourceLabel) -> SourceLabel:
        return replace(label, color=readable_on(label.color, panel, LABEL_CONTRAST))

    display = LineDisplay(
        window.choices.target,
        second(window),
        options(window.local_view.look),
        replace(
            labels,
            sources={key: readable(each) for key, each in labels.sources.items()},
            you=readable(labels.you),
            own_source=window.source,
            show_source=window.look.show_source,
            show_language=(
                window.look.show_language
                and window.look.language_label != LanguageLabel.NEVER
            ),
            language_once=window.look.language_label == LanguageLabel.ON_CHANGE,
            show_time=False,
            spoken=spoken_in,
            delay=delay_text if window.look.show_delay else None,
            respoken=respoken,
        ),
        models=True,
    )
    window.canvas.view.set_display(display)


def ink(look: CaptionLook) -> Ink:
    label = readable_on(Ink().label.name(), look.background, LABEL_CONTRAST)
    ink = Ink(QColor(look.original), QColor(look.translation), QColor(label))
    return look_ink(ink, look)


def style(window: _Layout, look: CaptionLook | None = None) -> CaptionStyle:
    """The canvas's style for `look` (the window's)."""
    look = window.local_view.look if look is None else look
    translation = (
        None
        if window.choices.translation_size == window.choices.text_size
        else window.choices.translation_size
    )
    style = caption_style(
        look, translation, mine_only(window), window.line_choices.long_lines
    )
    if window.language_sizes is not None:
        style = replace(
            style,
            language_sizes=tuple(window.language_sizes.items()),
            translation_size=None,
        )
    return style


def apply_marks(marks: CaptionMarks, source: SurfaceDisplay | CaptionLook) -> None:
    if isinstance(source, SurfaceDisplay):
        marks.set_look(source, marks_panel(source.look))
        return
    marks.set_look(
        shown_links(source), marks_panel(source), coverage=source.word_link_coverage
    )


def apply_look(window: CaptionWindow, previous: CaptionLook) -> bool:
    """Apply layout, ink, and marks; return True if ``restyle()`` ran."""
    window._presentation.update_layout()
    look = window.local_view.look
    window.canvas.ink = ink(look)
    apply_marks(window.marks, window.local_view.display)
    if look.background != previous.background:
        window.restyle()
        return True
    if look.opacity != previous.opacity:
        # Opacity affects the panel and hover pill, leaving toolbar geometry intact.
        window.scroll_bar.set_ink(window.bar, transparent_panel=look.opacity < 0.25)
        window._interactions.style_line_actions()
    return False


def readings(window: _Layout) -> tuple[str, ...]:
    """Reading lines offered for the chosen and visible languages."""
    choices = window.choices
    named = (choices.spoken_language, choices.target, second(window))
    heard = (each for line in window.canvas.lines_in_view() for each in line.heard)
    found = {reading_lines.language_of(each) for each in (*named, *heard)}
    return tuple(sorted(each for each in found if reading_lines.one_click(each)))


def reads(learner: Learner | None, language: str | None) -> bool:
    found = reading_lines.reader(learner, language) if learner else None
    return found is not None and found.ready


def entry_changed(
    canvas: Canvas, marks: CaptionMarks, entry_id: EntryId, texts: tuple[str, ...]
) -> None:
    """Repaint only captions holding the changed entry, without relayout."""
    forgotten = marks.forget(entry_id, texts)
    for line, _, rect in canvas.placed:
        if line.key in forgotten:
            canvas.update(rect.toAlignedRect().adjusted(-4, -4, 4, 6))


def heard_language(window: _Layout) -> Language | None:
    return next(
        (
            line.heard[0]
            for line in reversed(window.canvas.view.lines)
            if line.source == window.source and line.heard
        ),
        None,
    )


SIZE_LANGUAGE_HOLD_SEC = 15.0


def resolve_spoken_language(
    explicit: Language | None,
    heard: Language | None,
    previous: Language | None,
    previous_at: float | None,
    now: float,
    *,
    hold: bool = False,
    hold_sec: float = SIZE_LANGUAGE_HOLD_SEC,
) -> tuple[Language | None, Language | None, float | None]:
    """Keep the last heard spoken language briefly or while Settings is open."""
    if explicit is not None:
        return explicit, explicit, now
    if heard is not None:
        return heard, heard, now
    if previous is not None and (
        hold or (previous_at is not None and now - previous_at < hold_sec)
    ):
        return previous, previous, previous_at
    return None, None, None


def size_languages(window: _Layout) -> tuple[Language, ...]:
    """The current original and translation languages, in display order."""
    owner = window._presentation
    clock = getattr(window, "clock", time.monotonic)
    spoken, _, _ = resolve_spoken_language(
        window.choices.spoken,
        heard_language(window),
        owner.last_heard_language,
        owner.last_heard_at,
        clock(),
        hold=bool(getattr(window, "settings_open", False)),
    )
    target = window.choices.target
    if spoken == target:
        target = second(window)
    return tuple(dict.fromkeys(code for code in (spoken, target) if code))


def sync_size_languages(window: _SizeDisplay) -> None:
    if window.language_sizes is None:
        return
    owner = window._presentation
    clock = getattr(window, "clock", time.monotonic)
    _, owner.last_heard_language, owner.last_heard_at = resolve_spoken_language(
        window.choices.spoken,
        window.heard_language(),
        owner.last_heard_language,
        owner.last_heard_at,
        clock(),
        hold=bool(getattr(window, "settings_open", False)),
    )
    languages = window.size_languages()
    if languages == owner.size_languages_cache:
        return
    owner.size_languages_cache = languages
    controls = getattr(window, "controls", None)
    if controls is not None:
        sync_size_controls(window, controls)
    popovers = getattr(window, "_popovers", None)
    if popovers is not None:
        popovers.refresh()
    window.size_languages_changed.emit()


def choose_size(window: _SizeControls, index: int, size: float) -> None:
    """Change the language in the named control, or the legacy role."""
    if window.language_sizes is not None:
        codes = window.size_languages()
        if index < len(codes):
            window.language_size_wanted.emit(str(codes[index]), size)
    elif index == 0:
        window.set_text_size(size)
    else:
        window.set_translation_size(size)


def step_text(window: _SizeControls, steps: int) -> None:
    size = size_readout(window, 0, window.view.text_size)
    choose_size(window, 0, stepped(size, steps, CAPTION_TEXT_SIZES))


def step_translation(window: _SizeControls, steps: int) -> None:
    size = size_readout(window, 1, window.choices.translation_size)
    choose_size(window, 1, stepped_translation(size, steps))


def size_readout(window: _Sizes, index: int, fallback: float) -> float:
    if window.language_sizes is None:
        return fallback
    codes = window.size_languages()
    return window.language_sizes.get(codes[index], 1.0) if index < len(codes) else 1.0


def text_sizes(
    view: CaptionLines, choices: WindowChoices, caption: float, translation: float
) -> WindowChoices | None:
    """Clamp both rows before deciding whether the window needs a settings write."""
    view.set_text_size(caption)
    caption = view.text_size
    translation = stepped_translation(translation, 0)
    if (caption, translation) == (choices.text_size, choices.translation_size):
        return None
    return replace(choices, text_size=caption, translation_size=translation)


def step_sizes(
    window: _Layout,
    step: int,
    previous_ratio: float | None,
    *,
    holding: bool,
    hovered: int | None,
    request_size: Callable[[str, float], None],
) -> tuple[float, float] | None:
    """Request per-language sizes or return the window-wide size and ratio."""
    if window.language_sizes is None:
        return zoom_rows(window.choices, step, previous_ratio)
    for code, size in zoom_languages(
        window, window.language_sizes, step, holding=holding, hovered=hovered
    ):
        request_size(str(code), size)
    return None


def zoom_languages(
    window: _Layout,
    sizes: Mapping[Language, float],
    step: int,
    *,
    holding: bool,
    hovered: int | None,
) -> list[tuple[Language, float]]:
    codes = size_languages(window)
    if holding and (placed := window.canvas.placed):
        held = next(
            (line for line, _, _ in placed if line.key == hovered),
            placed[-1][0],
        )

        # Incoming speech can switch languages while an older caption is held.
        codes = (
            tuple(dict.fromkeys(row.language for row in held.rows if row.language))
            or codes
        )
    if not codes:
        return []
    current = [sizes.get(code, 1.0) for code in codes]
    low, high = CAPTION_TEXT_SIZES
    factor = stepped(current[0], step, CAPTION_TEXT_SIZES) / current[0]
    factor = max(low / min(current), min(high / max(current), factor))
    return [(code, size * factor) for code, size in zip(codes, current, strict=True)]


def zoom_rows(
    choices: WindowChoices, step: int, previous_ratio: float | None
) -> tuple[float, float]:
    """Return the caption size and original ratio, before percentage rounding."""
    caption = choices.text_size
    ratio = previous_ratio or choices.translation_size / caption
    low, high = CAPTION_TEXT_SIZES
    target = stepped(caption, step, CAPTION_TEXT_SIZES)
    smallest = max(low, low / ratio)
    largest = min(high, high / ratio)
    return min(largest, max(smallest, target)), ratio


def sync_size_controls(window: _Sizes, controls: Mapping[str, QAction]) -> None:
    cap_low, cap_high = CAPTION_TEXT_SIZES
    cap = size_readout(window, 0, window.choices.text_size)
    controls["smaller"].setEnabled(cap > cap_low)
    controls["bigger"].setEnabled(cap < cap_high)
    low, high = TRANSLATION_SIZES
    size = size_readout(window, 1, window.choices.translation_size)
    controls["translation_smaller"].setEnabled(size > low)
    controls["translation_bigger"].setEnabled(size < high)
    controls["translation_same"].setEnabled(size != cap)


def translation_language(choices: WindowChoices, code: str) -> WindowChoices | None:
    if code == choices.translate_into:
        return None
    return replace(choices, translate_into=code)


def spoken_language(choices: WindowChoices, code: str | None) -> WindowChoices | None:
    if (code or None) == choices.spoken_language:
        return None
    return replace(choices, spoken_language=code or None)


def second_language(window: _Settings, code: str) -> Language | None:
    """The target whose second language needs changing, if any."""
    target = window.choices.target
    if target is not None and code != (second(window) or ""):
        return target
    return None


def choose_bar_language(window: _LanguageControls, field: str, code: str) -> None:
    """A choice from the language chip or its folded gear menu."""
    current = getattr(window.choices, field) or ""
    if code == current:
        return
    if window.save_preset_language is not None:
        window.save_preset_language(field, code)
    elif field == "spoken_language":
        window.set_spoken_language(code or None)
    else:
        window.set_language(code)
