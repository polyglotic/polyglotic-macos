"""Tests for sticky per-language font-size sliders during pauses or open Settings."""

from __future__ import annotations

from types import SimpleNamespace

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.ui_next.caption import presentation
from polyglotic_desktop.ui_next.views.caption_window import WindowChoices


def _stub_window(
    *,
    spoken: str | None = None,
    target: str = "en",
    heard: str | None = None,
    last_heard: str | None = None,
    last_heard_at: float | None = None,
    now: float = 100.0,
    settings_open: bool = False,
) -> SimpleNamespace:
    lines = (
        [SimpleNamespace(source="app", heard=(Language(heard),))]
        if heard is not None
        else []
    )
    return SimpleNamespace(
        source="app",
        mic=None,
        choices=WindowChoices(spoken_language=spoken, translate_into=target),
        second_languages={},
        language_sizes={},
        _presentation=SimpleNamespace(
            size_languages_cache=(),
            last_heard_language=Language(last_heard)
            if last_heard is not None
            else None,
            last_heard_at=last_heard_at,
        ),
        clock=lambda: now,
        settings_open=settings_open,
        canvas=SimpleNamespace(view=SimpleNamespace(lines=lines)),
        heard_language=lambda: Language(heard) if heard is not None else None,
        _sync_translation_size=lambda: None,
        _refresh_popovers=lambda: None,
        size_languages_changed=SimpleNamespace(emit=lambda: None),
        size_languages=lambda: (),
    )


def test_resolve_spoken_language_holds_briefly_and_while_settings_open() -> None:
    ja = Language("ja")
    ko = Language("ko")

    # Explicit spoken choice always wins immediately.
    assert presentation.resolve_spoken_language(ko, ja, ja, 10.0, 12.0, hold=True) == (
        ko,
        ko,
        12.0,
    )

    # Fresh heard language updates the sticky timestamp.
    assert presentation.resolve_spoken_language(
        None, ja, None, None, 100.0, hold=False
    ) == (ja, ja, 100.0)

    # Within the hold window, the last heard language stays sticky.
    assert presentation.resolve_spoken_language(
        None, None, ja, 100.0, 100.0 + presentation.SIZE_LANGUAGE_HOLD_SEC - 0.1
    ) == (ja, ja, 100.0)

    # Past the hold window with Settings closed, it expires cleanly.
    assert presentation.resolve_spoken_language(
        None, None, ja, 100.0, 100.0 + presentation.SIZE_LANGUAGE_HOLD_SEC
    ) == (None, None, None)

    # Past the hold window with Settings open, it remains sticky until closed.
    assert presentation.resolve_spoken_language(
        None,
        None,
        ja,
        100.0,
        100.0 + presentation.SIZE_LANGUAGE_HOLD_SEC + 60.0,
        hold=True,
    ) == (ja, ja, 100.0)


def test_size_languages_keeps_spoken_slider_order_during_pause_then_expires() -> None:
    window = _stub_window(heard="ja", target="en", now=100.0)
    window.size_languages = lambda: presentation.size_languages(window)

    presentation.sync_size_languages(window)
    assert window._presentation.size_languages_cache == (Language("ja"), Language("en"))

    # Speech pauses: keep (ja, en) in the exact same order within 15 s.
    window.canvas.view.lines = []
    window.heard_language = lambda: None
    window.clock = lambda: 108.0
    presentation.sync_size_languages(window)
    assert window._presentation.size_languages_cache == (Language("ja"), Language("en"))

    # Settings popover opens past the timeout: keep (ja, en) visible.
    window.settings_open = True
    window.clock = lambda: 200.0
    presentation.sync_size_languages(window)
    assert window._presentation.size_languages_cache == (Language("ja"), Language("en"))

    # Settings closes past the timeout: expire cleanly to (en,).
    window.settings_open = False
    presentation.sync_size_languages(window)
    assert window._presentation.size_languages_cache == (Language("en"),)
