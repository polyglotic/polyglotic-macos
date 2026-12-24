"""Caption window and lookup card actions."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QPushButton,
    QWidget,
)
from tests.ui.fakes import chinese_tools
from tests.ui.test_everything_else import APP as PANEL_APP
from tests.ui_next import test_lookup_card as cards
from tests.ui_next.made_up import EN, at_one_moment, finished_updates
from tests.ui_next.test_caption_panel import DARK, LIGHT, _app
from tests.ui_next.test_lookup_card import card, find, mouse, window
from tests.ui_next.test_transcript_lookup import both, listed
from tests.ui_next.test_transcript_lookup import find as transcript_find
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import caption_archive
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import CaptionUpdate, Clause
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.settings_popover import SURFACE as DARK_POPOVER
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import LIGHT_PANEL
from polyglotic_desktop.ui_next.views.contrast import contrast
from polyglotic_desktop.ui_next.views.lookup import LookupContext, WordAt
from polyglotic_desktop.ui_next.views.placement import Rect

windows = cards.windows
keys = cards.keys
problem = cards.problem
__all__ = ["both", "keys", "problem", "windows"]


def _render_widget(widget: QWidget) -> QImage:
    image = QImage(widget.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    widget.render(image, renderFlags=QWidget.RenderFlag.DrawChildren)
    return image


def _assert_colour_close(actual: QColor, expected: str, *, tol: int = 3) -> None:
    target = QColor(expected)
    for channel in (QColor.red, QColor.green, QColor.blue):
        assert abs(channel(actual) - channel(target)) <= tol, (
            actual.name(),
            expected,
        )


def _sample_surface(widget: QWidget) -> QColor:
    image = _render_widget(widget)
    # Sample near the top-left interior corner (inside the rounded border, clear of widgets).
    x = round(6 * image.devicePixelRatio())
    y = round(6 * image.devicePixelRatio())
    return image.pixelColor(x, y)


# -- 1. 1-step Save sentence inside LookupCard -----------------------------------------


def test_lookup_card_saves_and_unsaves_sentence_in_one_step_without_activating(
    both: tuple[CaptionWindows, Transcripts], qapp: QApplication
) -> None:
    cap_windows, transcripts = both
    shown = cap_windows.windows["app"]
    panel = transcripts.side_panels.shown[shown]
    shared = card(cap_windows)
    tools = cap_windows.learner
    assert tools is not None

    shown.setGeometry(480, 600, 960, 360)
    at_one_moment(shown)
    shown.canvas.repaint()
    qapp.processEvents()
    word, at = find(shown, "电脑")
    mouse(shown, "press", at)
    mouse(shown, "release", at)
    qapp.processEvents()

    assert shared.pinned and shared.isVisible()
    assert bool(shared.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
    assert shared.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert shared.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert not shared.hasFocus()

    # Word actions stay intact alongside the new Save sentence action below context.
    hits = {hit: rect for rect, hit in shared.card_layout.hits}
    assert {"save", "known", "copy", "save_sentence"} <= hits.keys()
    assert any(run.text == "Save sentence" for run in shared.card_layout.painted.runs)
    assert shared.tip("save_sentence") == "Save this sentence"
    context_bottom = max(
        block.at.y() + block.layout.boundingRect().height()
        for block in shared.card_layout.painted.blocks
    )
    assert hits["save_sentence"].top() >= context_bottom - 2.0

    # 1-step click saves the sentence directly from LookupCard without dismissing it.
    before_sentences = len(tools.vocabulary.sentences)
    QTest.mouseClick(
        shared,
        Qt.MouseButton.LeftButton,
        pos=hits["save_sentence"].center().toPoint(),
    )
    qapp.processEvents()

    assert shared.pinned and shared.isVisible()
    assert bool(shared.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
    assert not shared.hasFocus()
    assert len(tools.vocabulary.sentences) == before_sentences + 1
    assert shown._saved_line(word.key)
    assert panel.tabs["saved"].text() == "Saved (1)"
    assert any(
        run.text == "✓ Sentence saved" for run in shared.card_layout.painted.runs
    )
    assert shared.tip("save_sentence") == "Remove from your saved sentences"

    # Preserves word Save / Known in the same pinned card.
    save_word_rect = next(
        rect for rect, hit in shared.card_layout.hits if hit == "save"
    )
    QTest.mouseClick(
        shared, Qt.MouseButton.LeftButton, pos=save_word_rect.center().toPoint()
    )
    qapp.processEvents()
    assert shared.model.card().saved

    # Clicking again unsaves the sentence and reverts the button label.
    saved_sentence_rect = next(
        rect for rect, hit in shared.card_layout.hits if hit == "save_sentence"
    )
    QTest.mouseClick(
        shared,
        Qt.MouseButton.LeftButton,
        pos=saved_sentence_rect.center().toPoint(),
    )
    qapp.processEvents()
    assert not shown._saved_line(word.key)
    assert panel.tabs["saved"].text() == "Saved"
    assert any(run.text == "Save sentence" for run in shared.card_layout.painted.runs)


def test_lookup_card_handles_already_saved_and_unavailable_sentence_states(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown, shared = window(windows), card(windows)
    shown.canvas.repaint()
    qapp.processEvents()

    # Pre-save the line via the caption hover bookmark, then pin a word on that line.
    word, at = find(shown, "电脑")
    # Synthetic moves leave the system cursor parked outside the window.
    pointer = shown.mapToGlobal(at).toPoint()
    shown.pointer = lambda: pointer
    mouse(shown, "move", at, held=False)
    qapp.processEvents()
    shown.line_save_button.click()
    qapp.processEvents()
    assert shown.save_strip is not None
    shown.save_strip.save_button.click()
    qapp.processEvents()
    assert shown._saved_line(word.key)

    mouse(shown, "press", at)
    mouse(shown, "release", at)
    qapp.processEvents()
    assert shared.pinned
    assert any(
        run.text == "✓ Sentence saved" for run in shared.card_layout.painted.runs
    )

    # Hover card (unpinned) never exposes Save sentence or any clickable hits.
    shared.close_card()
    mouse(shown, "move", at, held=False)
    assert shown._still_over.isActive()
    shown._still_over.timeout.emit()
    qapp.processEvents()
    shared._hover.timeout.emit()
    assert shared.isVisible() and not shared.pinned
    assert not shared.card_layout.hits

    # Unavailable-save state (standalone card with no caption/transcript origin):
    # no Save sentence button is shown, and invoking it is a safe no-op.
    standalone = LookupCard(windows.learner)
    try:
        area = Rect(0, 0, 1920, 1040)
        standalone.pin(
            WordAt(
                "电脑",
                LookupContext("我的电脑", "My computer"),
                (2, 4),
                Rect(100, 200, 40, 24),
                Rect(80, 200, 240, 24),
                area,
                (1, 0, 2, 4),
                "zh",
            ),
            origin=None,
        )
        qapp.processEvents()
        assert all(hit != "save_sentence" for _, hit in standalone.card_layout.hits)
        standalone.do("save_sentence")
        assert standalone.isVisible()
    finally:
        standalone.close_card()
        standalone.deleteLater()


def test_hover_recovers_after_closing_a_pin_and_missing_a_leave(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown, shared = window(windows), card(windows)
    _, at = find(shown, "电脑")
    on_word = shown.mapToGlobal(at).toPoint()
    pointer = on_word
    shown.pointer = lambda: pointer
    mouse(shown, "press", at)
    mouse(shown, "release", at)
    assert shared.pinned and shared.isVisible()
    shared.close_card()

    mouse(shown, "move", at, held=False)
    assert shared._hover.isActive()
    pointer = shown.mapToGlobal(QPoint(-1, -1))
    shown._still_over.timeout.emit()
    assert not shared._hover.isActive()
    assert not shared.isVisible()
    assert shown._band_out.isActive()
    shown._band_out.timeout.emit()

    pointer = on_word
    mouse(shown, "move", at, held=False)
    assert shown._still_over.isActive()
    shown._still_over.timeout.emit()
    shared._hover.timeout.emit()
    qapp.processEvents()
    assert shared.isVisible() and not shared.pinned
    assert not shared.card_layout.hits


def test_lookup_card_saves_sentence_from_transcript_canvas(
    both: tuple[CaptionWindows, Transcripts], qapp: QApplication
) -> None:
    cap_windows, transcripts = both
    shared = card(cap_windows)
    panel = transcripts.side_panels.shown[cap_windows.windows["app"]]
    canvas = listed(transcripts)
    canvas.repaint()
    qapp.processEvents()

    _, at = transcript_find(canvas, "电脑")
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=at.toPoint())
    qapp.processEvents()

    assert shared.pinned and shared.isVisible()
    save_sentence = next(
        (rect for rect, hit in shared.card_layout.hits if hit == "save_sentence"), None
    )
    assert save_sentence is not None
    QTest.mouseClick(
        shared, Qt.MouseButton.LeftButton, pos=save_sentence.center().toPoint()
    )
    qapp.processEvents()

    assert panel.tabs["saved"].text() == "Saved (1)"
    assert any(
        run.text == "✓ Sentence saved" for run in shared.card_layout.painted.runs
    )


# -- 2. Explicit Edit button on hovered caption lines ----------------------------------


def test_hovered_caption_line_edit_button_opens_inline_editor_and_persists(
    qapp: QApplication, history_file: Path
) -> None:
    tools = chinese_tools()
    now = datetime(2026, 12, 15, tzinfo=UTC)
    retention = Retention(KeepFor.FOREVER)
    history = caption_archive(
        lambda: SqliteHistory(history_file, rules=retention),
        rules=retention,
        now=lambda: now,
        enabled=True,
    )
    assert history is not None
    cap_windows = CaptionWindows(
        None, MIC, lambda: [Rect(0, 0, 1920, 1040)], learner=tools
    )
    cap_windows.line_for = history.line_for

    def _record_caption(update: CaptionUpdate) -> None:
        history(update)

    transcripts = Transcripts(
        cap_windows,
        None,
        learner=tools,
        areas=lambda: [Rect(0, 0, 1920, 1040)],
        finished_caption=_record_caption,
        edit_line=history.recorder.edit_line,
    )
    try:
        cap_windows.set_captioned([("app", APP)])
        shown = cap_windows.windows["app"]
        at_one_moment(shown)
        shown.set_spoken_language(None)
        shown.setGeometry(80, 560, 760, 320)
        updates = finished_updates(2, APP)
        target_update = replace(
            updates[-1],
            clauses=(Clause("我喝茶。", {EN: "I drink tea."}),),
        )
        for update in (updates[0], target_update):
            cap_windows.apply(update)
            transcripts.apply(update)
        qapp.processEvents()
        shown.canvas.repaint()

        before_width = shown.canvas._width()
        before_placed = [(ln.key, rect) for ln, _, rect in shown.canvas.placed]
        line, _, rect = shown.canvas.placed[-1]

        mouse(shown, "move", rect.center(), held=False)
        qapp.processEvents()

        assert shown.hovered_line == line.key
        assert shown.line_actions.isVisible()
        assert shown.line_edit_button.isVisible()
        assert shown.line_edit_button.isEnabled()
        assert shown.line_edit_button.objectName() == "caption_window.line_actions.edit"
        assert shown.line_edit_button.toolTip() == "Edit (E)"
        assert shown.line_edit_button.accessibleName() == "Edit"
        assert shown.line_edit_button.focusPolicy() == Qt.FocusPolicy.NoFocus
        # Canonical order: Save | Listen | Copy | Edit.
        assert shown.line_copy_button.x() < shown.line_edit_button.x()
        # Zero layout shift.
        assert shown.canvas._width() == before_width
        assert [(ln.key, r) for ln, _, r in shown.canvas.placed] == before_placed

        # Clicking Edit opens the docked SidePanel inline editor for that exact line.
        shown.line_edit_button.click()
        qapp.processEvents()

        panel = transcripts.side_panels.shown.get(shown)
        assert panel is not None and panel.isVisible()
        editor = panel.findChild(QWidget, "transcript_window.editor")
        assert editor is not None and editor.isVisible()
        original = editor.findChild(QLineEdit, "transcript_window.editor.original")
        translation = editor.findChild(
            QLineEdit, "transcript_window.editor.translation"
        )
        save_btn = editor.findChild(QPushButton, "transcript_window.editor.save")
        assert original is not None and translation is not None and save_btn is not None
        assert original.text() == "我喝茶。"
        assert translation.text() == "I drink tea."

        original.setText("我喝咖啡。")
        translation.setText("I drink coffee.")
        save_btn.click()
        qapp.processEvents()

        assert panel.model.lines[-1].rows[0].text == "我喝咖啡。"
        assert panel.model.lines[-1].rows[1].text == "I drink coffee."
        saved = list(tools.vocabulary.sentences)
        assert any(s.original == "我喝咖啡。" for s in saved)

        ref = history.line_for(target_update.caption_id)
        assert ref is not None
        history.finish_session()
        assert history.recorder.flush()
        archive = SqliteHistory(history_file, rules=retention)
        try:
            (stored,) = archive.lines_for_refs([ref])
            assert stored.edited_original == "我喝咖啡。"
            assert stored.edited_translation == "I drink coffee."
        finally:
            archive.close()
    finally:
        transcripts.close()
        cap_windows.close()
        history.close()


def test_hovered_caption_line_edit_shortcut_and_disabled_without_learner(
    qapp: QApplication,
) -> None:
    # Without learner, Edit button stays disabled.
    no_learner = CaptionWindows(None, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    try:
        no_learner.set_captioned([("app", APP)])
        shown = no_learner.windows["app"]
        shown.setGeometry(80, 560, 760, 320)
        for update in finished_updates(2, APP):
            no_learner.apply(update)
        qapp.processEvents()
        shown.canvas.repaint()
        _, _, rect = shown.canvas.placed[-1]
        mouse(shown, "move", rect.center(), held=False)
        qapp.processEvents()
        assert shown.line_edit_button.isVisible()
        assert not shown.line_edit_button.isEnabled()
    finally:
        no_learner.close()

    # With learner + SidePanels, pressing E on a hovered caption line opens inline editor.
    tools = chinese_tools()
    cap_windows = CaptionWindows(
        None, MIC, lambda: [Rect(0, 0, 1920, 1040)], learner=tools
    )
    transcripts = Transcripts(
        cap_windows, None, learner=tools, areas=lambda: [Rect(0, 0, 1920, 1040)]
    )
    try:
        cap_windows.set_captioned([("app", APP)])
        shown = cap_windows.windows["app"]
        shown.setGeometry(80, 560, 760, 320)
        for update in finished_updates(2, APP):
            cap_windows.apply(update)
            transcripts.apply(update)
        qapp.processEvents()
        shown.canvas.repaint()
        _, _, rect = shown.canvas.placed[-1]
        mouse(shown, "move", rect.center(), held=False)
        qapp.processEvents()
        QTest.keyClick(shown, Qt.Key.Key_E)
        qapp.processEvents()
        panel = transcripts.side_panels.shown.get(shown)
        assert panel is not None and panel.isVisible()
        editor = panel.findChild(QWidget, "transcript_window.editor")
        assert editor is not None and editor.isVisible()
    finally:
        transcripts.close()
        cap_windows.close()


# -- 3. Light SettingsPopover matching Light caption panel -----------------------------


def test_settings_popover_matches_light_panel_and_preserves_dark(
    qapp: QApplication,
) -> None:
    with _app() as app:
        win = app.windows.windows[PANEL_APP]
        win.show_band(True)
        win.buttons["settings"].click()
        pop = win.popover
        assert pop is not None and pop.isVisible()
        qapp.processEvents()

        # Default Dark panel -> dark popover preserved.
        assert win.look.background == DARK
        _assert_colour_close(_sample_surface(pop), DARK_POPOVER)

        # Switch to Light panel while popover is open -> popover live-updates to Light!
        pop.panel.buttons[1].click()
        qapp.processEvents()
        assert win.look.background == LIGHT
        _assert_colour_close(_sample_surface(pop), LIGHT_PANEL)
        # Verify stylesheet text and muted contrast tokens are dark-on-light (>= 4.5:1).
        sheet = pop.styleSheet()
        palette = pop._palette()
        assert palette.surface == LIGHT_PANEL
        assert f"color: {palette.text};" in sheet
        assert contrast(palette.text, palette.surface) >= 7.0
        assert contrast(palette.dim, palette.surface) >= 4.5
        assert contrast(palette.accent, palette.surface) >= 4.5

        # Languages popover also opens in Light theme while panel is Light.
        win.close_settings()
        win.toggle_languages()
        lang_pop = win.languages
        assert lang_pop is not None and lang_pop.isVisible()
        qapp.processEvents()
        _assert_colour_close(_sample_surface(lang_pop), LIGHT_PANEL)
        win.close_settings()

        # Re-open settings popover, switch back to Dark -> restores Dark popover.
        win.buttons["settings"].click()
        qapp.processEvents()
        pop.panel.buttons[0].click()
        qapp.processEvents()
        assert win.look.background == DARK
        _assert_colour_close(_sample_surface(pop), DARK_POPOVER)

        # Match the app: follows light and dark window_theme live!
        pop.panel.buttons[2].click()
        qapp.processEvents()
        assert win.look.background == LIGHT  # _app starts with window_theme="light"
        _assert_colour_close(_sample_surface(pop), LIGHT_PANEL)
        app.hub.settings.window_theme.buttons[2].click()  # Dark app theme
        qapp.processEvents()
        assert win.look.background == DARK
        _assert_colour_close(_sample_surface(pop), DARK_POPOVER)


def test_joined_window_settings_popover_matches_light_panel(qapp: QApplication) -> None:
    with _app(joined=True) as app:
        joined = app.windows.joined_window
        assert joined is not None
        joined.show_bands(True)
        joined.toggle_settings()
        pop = joined.popover
        assert pop is not None and pop.isVisible()
        qapp.processEvents()

        _assert_colour_close(_sample_surface(pop), DARK_POPOVER)
        pop.panel.buttons[1].click()
        qapp.processEvents()
        assert joined.look.background == LIGHT
        _assert_colour_close(_sample_surface(pop), LIGHT_PANEL)

        pop.panel.buttons[0].click()
        qapp.processEvents()
        assert joined.look.background == DARK
        _assert_colour_close(_sample_surface(pop), DARK_POPOVER)
