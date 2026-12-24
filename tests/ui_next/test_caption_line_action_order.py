"""Line action order and interaction across caption surfaces."""

from __future__ import annotations

import json
from collections.abc import Callable, Generator, Iterator
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimeZone
from PySide6.QtGui import QAction, QColor, QImage, QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid
from tests.ui.fakes import chinese_tools
from tests.ui_next.history_seed import history_archive
from tests.ui_next.test_karaoke_playback import _silent_session, _SpySpeaker

from polyglotic_desktop.app.sessions import caption_archive
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    WordLink,
)
from polyglotic_desktop.core.listening.display import RowKind, WordLinks
from polyglotic_desktop.core.listening.sources import (
    MIC,
    WHOLE_SYSTEM,
    SourceId,
    SourceLabel,
)
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.theme import MARGIN
from polyglotic_desktop.ui_next.archive_presentation import PLAYING_WORD_ROLE
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.line_actions import (
    LineActionKey,
)
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.panel_cards import SavedCard, SavedCardKeys
from polyglotic_desktop.ui_next.render.caption_layout import LINK_MARK, Ink, link_ink
from polyglotic_desktop.ui_next.saved_sentence_row import SentenceRow
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.settings_popover import SettingsPopover
from polyglotic_desktop.ui_next.transcript_window import (
    CaptionLineCanvas,
    TranscriptWindow,
)
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_PANEL,
    LIGHT_TEXT,
    CaptionLook,
)
from polyglotic_desktop.ui_next.views.contrast import AA_TEXT, _mix, contrast
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.transcript import Transcript, TranscriptChoices


def _theme(dark: bool) -> style.Theme:
    palette = MARGIN.dark if dark else MARGIN.light
    return style.Theme(asdict(palette), MARGIN.heading_family, dark=dark)


APP = SourceId("video")
ZH, EN = Language("zh"), Language("en")
AREA = Rect(0, 0, 1920, 1040)
NOW = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)

SAMPLE_ORIG = "我们明天去图书馆看书。"
SAMPLE_TRANS = "We are going to the library tomorrow to read."
SAMPLE_LINKS = (
    ((0, 2), (0, 2), True),
    ((2, 4), (28, 36), True),
    ((5, 8), (20, 27), True),
    ((8, 10), (40, 44), True),
)


def _linked_update(
    cid: str,
    source: SourceId = APP,
    original: str = SAMPLE_ORIG,
    translation: str = SAMPLE_TRANS,
    links: tuple[tuple[tuple[int, int], tuple[int, int], bool], ...] = SAMPLE_LINKS,
) -> CaptionUpdate:
    clause_links = tuple(WordLink(a, b, key, 0.95) for a, b, key in links)
    return CaptionUpdate(
        CaptionId(cid),
        source,
        CaptionKind.FINISHED,
        (Clause(original, {EN: translation}, links={EN: clause_links}),),
        ZH,
        (ZH,),
    )


def _simple_update(
    cid: str,
    text: str,
    translation: str = "",
    source: SourceId = APP,
) -> CaptionUpdate:
    translations = {EN: translation} if translation else {}
    return CaptionUpdate(
        CaptionId(cid),
        source,
        CaptionKind.FINISHED,
        (Clause(text, translations),),
        ZH,
        (ZH,),
    )


def _render_image(widget: QWidget) -> QImage:
    widget.repaint()
    return widget.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)


def _rect_diff_pixels(a: QImage, b: QImage, x0: int, y0: int, x1: int, y1: int) -> int:
    x0 = max(0, min(x0, a.width() - 1))
    y0 = max(0, min(y0, a.height() - 1))
    x1 = max(x0 + 1, min(x1, a.width()))
    y1 = max(y0 + 1, min(y1, a.height()))
    changed = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            if a.pixel(x, y) != b.pixel(x, y):
                changed += 1
    return changed


def _mean_luma(img: QImage, x0: int, y0: int, x1: int, y1: int) -> float:
    x0 = max(0, min(x0, img.width() - 1))
    y0 = max(0, min(y0, img.height() - 1))
    x1 = max(x0 + 1, min(x1, img.width()))
    y1 = max(y0 + 1, min(y1, img.height()))
    total = 0.0
    count = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            c = img.pixelColor(x, y)
            total += 0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue()
            count += 1
    return total / max(1, count)


def _send_hover(widget: QWidget, pos: QPointF) -> None:
    global_pos = QPointF(widget.mapToGlobal(pos.toPoint()))
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        pos,
        global_pos,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(widget, event)


def _hover_row_margin(canvas: CaptionLineCanvas) -> None:
    """Hold the row tint constant while measuring word and link pixels."""
    line, rect = canvas.placed[0]
    _send_hover(canvas, QPointF(rect.left() - 2, rect.center().y()))
    QApplication.processEvents()
    assert canvas.hovered_line == line.key
    assert canvas.hovered is None and canvas._input.hovered_link is None


# -- 1. Canonical line-action order ----------------------------------------------------


def test_canonical_line_action_order_helper() -> None:
    from polyglotic_desktop.ui_next.kit.line_actions import (
        CANONICAL_LINE_ACTION_ORDER,
        order_line_actions,
    )

    assert CANONICAL_LINE_ACTION_ORDER == (
        LineActionKey.LISTEN,
        LineActionKey.COPY,
        LineActionKey.EDIT,
        LineActionKey.SAVE,
    )
    shuffled = (
        (LineActionKey.SHOW_IN_TRANSCRIPT, "reveal"),
        (LineActionKey.EDIT, "edit"),
        (LineActionKey.COPY, "copy"),
        (LineActionKey.SAVE, "save"),
        (LineActionKey.LISTEN, "listen"),
    )
    ordered = order_line_actions(shuffled, extras=(LineActionKey.SHOW_IN_TRANSCRIPT,))
    assert [k for k, _ in ordered] == [
        LineActionKey.LISTEN,
        LineActionKey.COPY,
        LineActionKey.EDIT,
        LineActionKey.SAVE,
        LineActionKey.SHOW_IN_TRANSCRIPT,
    ]
    # Subset preserves canonical relative order and appends extras in order.
    subset = (
        (LineActionKey.MORE, "more"),
        (LineActionKey.EDIT, "edit"),
        (LineActionKey.DELETE, "delete"),
        (LineActionKey.LISTEN, "play"),
    )
    assert [
        k
        for k, _ in order_line_actions(
            subset, extras=(LineActionKey.DELETE, LineActionKey.MORE)
        )
    ] == [
        LineActionKey.LISTEN,
        LineActionKey.EDIT,
        LineActionKey.DELETE,
        LineActionKey.MORE,
    ]
    # core keys and duplicates in extras must not push listed extras behind unlisted
    # items.
    assert [
        k
        for k, _ in order_line_actions(
            ((LineActionKey.MORE, "more"), (LineActionKey.DELETE, "delete")),
            extras=(LineActionKey.SAVE, LineActionKey.DELETE),
        )
    ] == [LineActionKey.DELETE, LineActionKey.MORE]
    assert [
        k
        for k, _ in order_line_actions(
            (
                (LineActionKey.MORE, "more"),
                (LineActionKey.ADJUST, "adjust"),
                (LineActionKey.DELETE, "delete"),
            ),
            extras=(
                LineActionKey.SAVE,
                LineActionKey.DELETE,
                LineActionKey.DELETE,
                LineActionKey.MORE,
            ),
        )
    ] == [LineActionKey.DELETE, LineActionKey.MORE, LineActionKey.ADJUST]


def test_canonical_line_action_order_across_all_surfaces(qapp: QApplication) -> None:
    tools = chinese_tools()
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
    transcripts = Transcripts(windows, None, learner=tools, areas=lambda: [AREA])
    try:
        windows.set_captioned([("app", APP)])
        caption: CaptionWindow = windows.windows["app"]
        caption.setGeometry(80, 560, 760, 320)
        update = _linked_update("order-1")
        windows.apply(update)
        transcripts.apply(update)
        qapp.processEvents()
        caption.canvas.repaint()

        _, _, rect = caption.canvas.placed[-1]
        _send_hover(caption, caption.canvas.mapTo(caption, rect.center()))
        qapp.processEvents()
        assert caption.line_actions.isVisible()
        assert (
            caption.line_listen_button.x()
            < caption.line_copy_button.x()
            < caption.line_edit_button.x()
            < caption.line_save_button.x()
        )

        transcript = transcripts.transcripts["app"]
        for learner in (tools, None):
            window = TranscriptWindow(
                "video",
                transcript,
                SourceLabel("Video", "#4dd0e1"),
                TranscriptChoices(),
                learner=learner,
            )
            try:
                window.resize(760, 260)
                window.show()
                qapp.processEvents()
                _hover_row_margin(window.list)
                pill = window.list._actions.pill
                assert pill is not None and pill.isVisible()
                buttons = pill.buttons
                listen = buttons[LineActionKey.LISTEN].x()
                copy = buttons[LineActionKey.COPY].x()
                save = buttons[LineActionKey.SAVE].x()
                if learner is None:
                    assert LineActionKey.EDIT not in buttons
                    assert listen < copy < save
                else:
                    assert listen < copy < buttons[LineActionKey.EDIT].x() < save
            finally:
                window.close()
                window.deleteLater()

        card = SavedCard(
            line=transcript.lines[0],
            original=SAMPLE_ORIG,
            translation=SAMPLE_TRANS,
            timestamp="10:00",
            source_label=SourceLabel("Video", "#4dd0e1"),
            language_code="zh",
            keys=SavedCardKeys(),
            can_play=True,
            can_copy=True,
            can_unsave=True,
            can_edit=True,
        )
        try:
            card.resize(360, 140)
            card.show()
            qapp.processEvents()
            assert card.unsave_button is not None
            assert card.play_button is not None
            assert card.copy_button is not None
            assert card.edit_button is not None
            assert (
                card.play_button.x()
                < card.copy_button.x()
                < card.edit_button.x()
                < card.unsave_button.x()
                < card.reveal_button.x()
            )
        finally:
            card.close()
            card.deleteLater()

        # Saved sentences have no Save button. Copy and Show live in More.
        sentence = SavedSentence("s1", SAMPLE_ORIG, SAMPLE_TRANS, (), NOW)
        row_host = QWidget()
        row = SentenceRow(sentence, "2026-12-16 10:00", row_host)
        row.resize(520, 120)
        row_host.resize(540, 140)
        try:
            row_host.show()
            qapp.processEvents()
            assert row.play.accessibleName() == "Read aloud"
            assert row.edit.accessibleName() == "Edit"
            assert (
                row.play.x()
                < row.edit.x()
                < row.adjust.x()
                < row.remove.x()
                < row.more.x()
            )
            menu_texts = [a.text() for a in row.menu.actions()]
            assert menu_texts[0] == "Copy" and menu_texts[1].startswith(
                "Show in transcript"
            )
        finally:
            row_host.close()
            row_host.deleteLater()

        caption.controls["transcript"].trigger()
        panel = transcripts.side_panels.shown[caption]
        panel.select_tab("transcript")
        panel.refresh()
        menu = panel.canvas.line_menu(panel.model.lines[0])
        texts = [a.text() for a in menu.actions()]
        assert texts.index("Copy") < texts.index("Edit") < texts.index("Save caption")
        menu.deleteLater()
    finally:
        transcripts.close()
        windows.close()


# -- 2. Word hover linkage highlighting in CaptionLineCanvas ---------------------------


def test_transcript_canvas_word_hover_highlights_partner_and_arc_in_light_and_dark(
    qapp: QApplication,
) -> None:
    for mode_name, look, theme in (
        (
            "dark",
            CaptionLook(
                word_links=WordLinks.ARROWS,
                said_in_link_colours=True,
                translation_in_link_colours=True,
            ),
            _theme(True),
        ),
        (
            "light",
            CaptionLook(
                background=LIGHT_PANEL,
                original=LIGHT_TEXT,
                translation="#7a4d00",
                word_links=WordLinks.ARROWS,
                said_in_link_colours=True,
                translation_in_link_colours=True,
            ),
            _theme(False),
        ),
    ):
        transcript = Transcript(APP, EN, mic=MIC)
        transcript.apply(_linked_update(f"hover-{mode_name}"))
        window = TranscriptWindow(
            "video",
            transcript,
            SourceLabel("Video", "#4dd0e1"),
            TranscriptChoices(),
            theme=theme,
            look=look,
        )
        try:
            window.resize(760, 260)
            window.show()
            qapp.processEvents()
            canvas = window.list
            window.set_theme(theme)
            canvas.set_look(look)
            qapp.processEvents()

            _hover_row_margin(canvas)
            base_img = _render_image(canvas)
            assert canvas.drawn, f"{mode_name}: expected drawn line"
            line, laid, at = canvas.drawn[0]
            orig_row = laid.rows[0]
            trans_row = laid.rows[1]
            # Hover "图书馆" (5..8) -> linked to "library" (20..27) in SAMPLE_LINKS.
            orig_rect = orig_row.rectangles(5, 8)[0].translated(
                at.x(), at.y() + orig_row.top
            )
            trans_rect = trans_row.rectangles(20, 27)[0].translated(
                at.x(), at.y() + trans_row.top
            )

            _send_hover(canvas, orig_rect.center())
            qapp.processEvents()
            assert canvas.hovered is None
            assert canvas._input.hovered_link is not None, (
                f"{mode_name}: paint-only link hover must be set without learner/card"
            )
            hover_img = _render_image(canvas)

            # 1. Hovered word pixels changed.
            orig_diff = _rect_diff_pixels(
                base_img,
                hover_img,
                int(orig_rect.left()) - 2,
                int(orig_rect.top()),
                int(orig_rect.right()) + 2,
                int(orig_rect.bottom()),
            )
            assert orig_diff > 10, f"{mode_name}: hovered word must highlight"

            # 2. Linked partner word on paired translation row pixels changed!
            partner_diff = _rect_diff_pixels(
                base_img,
                hover_img,
                int(trans_rect.left()) - 2,
                int(trans_rect.top()),
                int(trans_rect.right()) + 2,
                int(trans_rect.bottom()),
            )
            assert partner_diff > 10, (
                f"{mode_name}: linked partner word on paired row must highlight"
            )

            # 3. Connecting link arc gap between original and translation changed!
            gap_top = int(orig_rect.bottom()) + 1
            gap_bottom = int(trans_rect.top()) - 1
            gap_left = int(min(orig_rect.center().x(), trans_rect.center().x())) - 12
            gap_right = int(max(orig_rect.center().x(), trans_rect.center().x())) + 12
            assert gap_bottom > gap_top
            arc_diff = _rect_diff_pixels(
                base_img, hover_img, gap_left, gap_top, gap_right, gap_bottom
            )
            assert arc_diff > 3, (
                f"{mode_name}: connecting link arc between hovered word and partner must be emphasized"
            )

            # 4. Hover pill and karaoke said_now stay functional alongside hover.
            assert canvas._actions.pill is not None and canvas._actions.pill.isVisible()
            canvas.said_now = {
                line.key: [
                    Words(RowKind.ORIGINAL, 0, 0, 2),
                    Words(RowKind.TRANSLATION, 0, 0, 2),
                ]
            }
            karaoke_img = _render_image(canvas)
            assert karaoke_img != hover_img
        finally:
            window.close()
            window.deleteLater()


def test_hover_link_fill_preserves_wcag_aa_in_light_and_dark() -> None:
    from polyglotic_desktop.ui_next.render.caption_marks import (
        LIGHT_LINK_CONTRAST,
        LINK_COLORS,
        LINK_CONTRAST,
    )
    from polyglotic_desktop.ui_next.render.word_links_control import hover_link_fill
    from polyglotic_desktop.ui_next.views.contrast import readable_on

    for light, bg, base_inks in (
        (False, "#11151d", ("#e9ecf1", "#f2c14e")),
        (True, LIGHT_PANEL, (LIGHT_TEXT, "#7a4d00")),
        (True, "#ffffff", ("#15171c", "#7a4d00")),
    ):
        ink_spec = Ink(
            QColor(base_inks[0]),
            QColor(base_inks[1]),
            QColor("#888888"),
            1.0,
            panel=bg,
            said_in_link_colours=True,
            translation_in_link_colours=True,
        )
        min_c = (
            LIGHT_LINK_CONTRAST
            if bg == LIGHT_PANEL
            else (LINK_CONTRAST if light else AA_TEXT)
        )
        for raw in LINK_COLORS:
            mark_color = QColor(readable_on(raw, bg, min_c))
            rendered_orig = link_ink(mark_color, ink_spec, QColor(base_inks[0])).name()
            rendered_trans = link_ink(mark_color, ink_spec, QColor(base_inks[1])).name()
            inks = (*base_inks, rendered_orig, rendered_trans)
            fill = hover_link_fill(raw, bg, inks, light=light)
            blended = _mix(bg, raw, fill.alphaF())
            for ink in inks:
                assert contrast(ink, blended) >= AA_TEXT, (
                    f"light={light} bg={bg} raw={raw} ink={ink} alpha={fill.alphaF():.3f} "
                    f"blended={blended} ratio={contrast(ink, blended):.2f}"
                )
    # When no non-zero translucent tint can meet AA, hover_link_fill must fall back to 0.0 (never 0.10).
    edge_bg = "#11151d"
    tight_ink = next(
        f"#{v:02x}{v:02x}{v:02x}"
        for v in range(256)
        if contrast(f"#{v:02x}{v:02x}{v:02x}", edge_bg) >= AA_TEXT
    )
    assert AA_TEXT <= contrast(tight_ink, edge_bg) < 4.65
    assert hover_link_fill("#ffffff", edge_bg, (tight_ink,), light=False).alpha() == 0
    assert hover_link_fill("#5c9dff", edge_bg, ("#222222",), light=False).alpha() == 0


def _sample_span_contrast(
    img: QImage, x0: int, y0: int, x1: int, y1: int, *, light: bool
) -> tuple[float, str, str]:
    """Measure opaque interior foreground vs fill contrast inside a painted span."""
    from collections import Counter

    x0 = max(0, min(x0, img.width() - 1))
    y0 = max(0, min(y0, img.height() - 1))
    x1 = max(x0 + 1, min(x1, img.width()))
    y1 = max(y0 + 1, min(y1, img.height()))
    counts: Counter[str] = Counter(
        img.pixelColor(x, y).name() for y in range(y0, y1) for x in range(x0, x1)
    )
    bg_hex = counts.most_common(1)[0][0]

    # Pick the strongest glyph core pixel (darkest on light theme, brightest on dark theme)
    # that appears at least 3 times so anti-aliased fringe noise doesn't skew the reading.
    def _luma(hex_col: str) -> float:
        c = QColor(hex_col)
        return 0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue()

    candidates = [h for h, n in counts.items() if h != bg_hex and n >= 3]
    assert candidates, (
        f"no glyph pixels found in ({x0},{y0})-({x1},{y1}) counts={counts.most_common(5)}"
    )
    fg_hex = min(candidates, key=_luma) if light else max(candidates, key=_luma)
    return contrast(fg_hex, bg_hex), fg_hex, bg_hex


def test_hovered_linked_text_pixel_contrast_meets_aa_in_light_and_dark(
    qapp: QApplication,
) -> None:
    """Actual painted glyph-over-fill contrast must meet WCAG AA (>= 4.5:1) in both
    Dark and Light themes, including forward, reverse, focused, and multi-link
    overlap."""
    overlap_links = (
        ((0, 2), (0, 2), True),
        ((5, 8), (16, 27), True),
        ((5, 8), (20, 27), True),  # overlapping second link on same span
        ((8, 10), (40, 44), True),
    )
    for mode_name, look, theme, light in (
        (
            "dark",
            CaptionLook(
                word_links=WordLinks.ARROWS,
                said_in_link_colours=True,
                translation_in_link_colours=True,
            ),
            _theme(True),
            False,
        ),
        (
            "light",
            CaptionLook(
                background=LIGHT_PANEL,
                original=LIGHT_TEXT,
                translation="#7a4d00",
                word_links=WordLinks.ARROWS,
                said_in_link_colours=True,
                translation_in_link_colours=True,
            ),
            _theme(False),
            True,
        ),
    ):
        transcript = Transcript(APP, EN, mic=MIC)
        transcript.apply(_linked_update(f"contrast-{mode_name}", links=overlap_links))
        window = TranscriptWindow(
            "video",
            transcript,
            SourceLabel("Video", "#4dd0e1"),
            TranscriptChoices(),
            theme=theme,
            look=look,
        )
        try:
            window.resize(780, 260)
            window.show()
            qapp.processEvents()
            canvas = window.list
            window.set_theme(theme)
            canvas.set_look(look)
            qapp.processEvents()
            canvas.repaint()
            line, laid, at = canvas.drawn[0]
            orig_row, trans_row = laid.rows[0], laid.rows[1]
            orig_box = orig_row.rectangles(5, 8)[0].translated(
                at.x(), at.y() + orig_row.top
            )
            trans_box = trans_row.rectangles(20, 27)[0].translated(
                at.x(), at.y() + trans_row.top
            )

            for focused in (False, True):
                canvas.focused_line = line.key if focused else None
                for direction, target_pos in (
                    ("forward", orig_box.center()),
                    ("reverse", trans_box.center()),
                ):
                    _send_hover(canvas, target_pos)
                    qapp.processEvents()
                    img = _render_image(canvas)
                    for span_name, box in (("orig", orig_box), ("partner", trans_box)):
                        ratio, fg_hex, bg_hex = _sample_span_contrast(
                            img,
                            int(box.left()) + 1,
                            int(box.top()) + 1,
                            int(box.right()) - 1,
                            int(box.bottom()) - 1,
                            light=light,
                        )
                        assert ratio >= AA_TEXT, (
                            f"{mode_name} focused={focused} {direction} {span_name}: "
                            f"{fg_hex} on {bg_hex} = {ratio:.2f}:1 (< {AA_TEXT}:1)"
                        )
        finally:
            window.close()
            window.deleteLater()


# -- 3. Clear stale side-panel transcript lines on new session start -------------------


def test_stale_side_panel_lines_clear_on_reopen_and_begin_listening_session(
    qapp: QApplication, tmp_path: Path
) -> None:
    clock_now = [NOW]
    windows = CaptionWindows(None, MIC, lambda: [AREA])
    windows.set_labels(
        {
            WHOLE_SYSTEM: SourceLabel("PC", "#669ce0"),
            MIC: SourceLabel("You", "#7c9cff"),
        },
        "You",
    )
    transcripts = Transcripts(
        windows, None, areas=lambda: [AREA], clock=lambda: clock_now[0]
    )
    clips = ClipRecorder(ClipStore(tmp_path / "clips.db"))
    coordinator = SessionRecordingCoordinator(
        windows=windows,
        transcripts=transcripts,
        clips=clips,
        history=None,
        session_audio=None,
        sync_mic=lambda: None,
        is_capturing=lambda _src: True,
    )
    try:
        # Session 1: open window with mic ON and feed primary + You/MIC lines.
        windows.set_captioned([("system", WHOLE_SYSTEM)])
        win1 = windows.windows["system"]
        win1.set_show_mic(True)
        qapp.processEvents()

        transcripts.apply(
            _simple_update("s1-1", "旧的一句", "Old line 1", WHOLE_SYSTEM)
        )
        clock_now[0] += timedelta(minutes=2)
        transcripts.apply(
            _simple_update("s1-mic", "我刚才说的", "My old mic line", MIC)
        )
        win1.controls["transcript"].trigger()
        panel1 = transcripts.side_panels.shown[win1]
        panel1.select_tab("transcript")
        panel1.refresh()
        assert len(panel1.model.lines) == 2

        # Mid-session language / mic toggle MUST NOT clear lines!
        win1.set_language("ja")
        win1.set_language("en")
        win1.set_show_mic(False)
        win1.set_show_mic(True)
        panel1.refresh()
        assert len(panel1.model.lines) == 2

        # Path A: Close all windows -> reopen same source -> stale lines MUST be gone!
        windows.set_captioned([])
        qapp.processEvents()
        clock_now[0] += timedelta(minutes=5)
        windows.set_captioned([("system", WHOLE_SYSTEM)])
        win2 = windows.windows["system"]
        win2.set_show_mic(True)
        win2.controls["transcript"].trigger()
        panel2 = transcripts.side_panels.shown[win2]
        panel2.select_tab("transcript")
        panel2.refresh()
        assert panel2.model.lines == ()
        assert transcripts.transcripts["system"].all_lines == ()

        # Feed Session 2 lines (primary + MIC) and open standalone TranscriptWindow too.
        transcripts.apply(
            _simple_update("s2-1", "新的一句", "New line 1", WHOLE_SYSTEM)
        )
        transcripts.apply(_simple_update("s2-mic", "新的麦克风", "New mic", MIC))
        transcripts.show("system")
        standalone = transcripts.shown["system"]
        panel2.refresh()
        assert len(panel2.model.lines) == 2
        assert len(standalone.transcript.all_lines) == 2

        # Path B: Window stays open, new listening session starts -> clears stale lines!
        clock_now[0] += timedelta(minutes=5)
        coordinator.begin_listening_session()
        qapp.processEvents()
        panel2.refresh()
        assert panel2.model.lines == ()
        assert transcripts.transcripts["system"].all_lines == ()
        assert standalone.transcript.all_lines == ()

        # Session 3 caption arrives cleanly without any stale lines from Session 1 or 2.
        transcripts.apply(
            _simple_update("s3-1", "第三轮", "Session 3 line", WHOLE_SYSTEM)
        )
        panel2.refresh()
        assert [ln.caption_id for ln in panel2.model.lines] == [CaptionId("s3-1")]
        assert [ln.caption_id for ln in standalone.transcript.all_lines] == [
            CaptionId("s3-1")
        ]
    finally:
        transcripts.close()
        windows.close()
        clips.close()


# -- 4. Light SettingsPopover segmented control contrast under Dark App theme ----------


def test_light_settings_popover_segmented_control_is_crisp_under_dark_app_theme(
    qapp: QApplication,
) -> None:
    old_sheet = qapp.styleSheet()
    windows = CaptionWindows(None, MIC, lambda: [AREA])
    try:
        windows.set_captioned([("app", APP)])
        win = windows.windows["app"]
        win.setGeometry(120, 480, 680, 260)

        # Case A: App = Dark, Caption Panel = Light
        qapp.setStyleSheet(style.stylesheet(_theme(True)))
        win.set_look(
            CaptionLook(
                panel="light",
                background=LIGHT_PANEL,
                original=LIGHT_TEXT,
                translation="#7a4d00",
            )
        )
        win.show_band(True)
        win.toggle_settings()
        pop = win.popover
        assert isinstance(pop, SettingsPopover) and pop.isVisible()
        qapp.processEvents()

        seg_img = _render_image(pop.panel)
        # Every segmented button in Light popover must have a bright Light surface (not dark app SURFACE_2/3).
        for idx, btn in enumerate(pop.panel.buttons):
            r = btn.geometry()
            # Sample top background band inside the composited segmented control.
            bg_luma = _mean_luma(
                seg_img, r.left() + 4, r.top() + 2, r.right() - 4, r.top() + 5
            )
            assert bg_luma > 180.0, (
                f"App Dark + Panel Light button[{idx}] ({btn.text()!r}) rendered dark background luma={bg_luma:.1f}"
            )
        track_luma = _mean_luma(seg_img, 2, 1, seg_img.width() - 2, 3)
        assert track_luma > 180.0, (
            f"App Dark + Panel Light Segmented track rendered dark luma={track_luma:.1f}"
        )

        # Case B: App = Light, Caption Panel = Dark
        qapp.setStyleSheet(style.stylesheet(_theme(False)))
        win.set_look(CaptionLook(panel="dark"))
        pop._sync_theme()
        qapp.processEvents()

        seg_dark_img = _render_image(pop.panel)
        for idx, btn in enumerate(pop.panel.buttons):
            r = btn.geometry()
            bg_luma = _mean_luma(
                seg_dark_img, r.left() + 4, r.top() + 2, r.right() - 4, r.top() + 5
            )
            assert bg_luma < 90.0, (
                f"App Light + Panel Dark button[{idx}] ({btn.text()!r}) rendered bright background luma={bg_luma:.1f}"
            )
        track_dark_luma = _mean_luma(seg_dark_img, 2, 1, seg_dark_img.width() - 2, 3)
        assert track_dark_luma < 90.0, (
            f"App Light + Panel Dark Segmented track rendered bright luma={track_dark_luma:.1f}"
        )
    finally:
        windows.close()
        qapp.setStyleSheet(old_sheet)


def _send_click(widget: QWidget, pos: QPointF) -> None:
    global_pos = QPointF(widget.mapToGlobal(pos.toPoint()))
    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
        event = QMouseEvent(
            kind,
            pos,
            global_pos,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton
            if kind is QEvent.Type.MouseButtonPress
            else Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(widget, event)


def _send_double_click(widget: QWidget, pos: QPointF) -> None:
    global_pos = QPointF(widget.mapToGlobal(pos.toPoint()))
    for kind in (QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseButtonRelease):
        event = QMouseEvent(
            kind,
            pos,
            global_pos,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton
            if kind is QEvent.Type.MouseButtonDblClick
            else Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(widget, event)


@pytest.mark.parametrize("history_on", [False, True])
def test_save_strip_and_adjust_strip_close_and_reject_stale_callbacks_on_reset(
    qapp: QApplication, tmp_path: Path, history_on: bool
) -> None:
    """Standalone pill/drag Save Strip and SidePanel Adjust Strip must close before
    reset, reject late edit/save/scroll callbacks, and leave fresh session clean with
    0 edits and live scroll following."""
    rules = Retention(KeepFor.FOREVER)
    hist = (
        caption_archive(
            lambda: history_archive(rules=rules),
            rules=rules,
            now=lambda: NOW,
            enabled=True,
        )
        if history_on
        else None
    )
    learner = chinese_tools()
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=learner)
    transcripts = Transcripts(
        windows, None, learner=learner, areas=lambda: [AREA], clock=lambda: NOW
    )
    clips = ClipRecorder(ClipStore(tmp_path / "clips.db"))
    coordinator = SessionRecordingCoordinator(
        windows=windows,
        transcripts=transcripts,
        clips=clips,
        history=hist,
        session_audio=None,
        sync_mic=lambda: None,
        is_capturing=lambda _src: True,
    )

    def feed(update: CaptionUpdate) -> None:
        if hist is not None:
            hist(update)
        transcripts.apply(update)

    try:
        coordinator.begin_listening_session()
        windows.set_captioned([("app", APP)])
        cap = windows.windows["app"]
        cap.controls["transcript"].trigger()
        panel = transcripts.side_panels.shown[cap]
        panel.select_tab("transcript")
        transcripts.show("app")
        tw = transcripts.shown["app"]
        tw.resize(760, 480)
        qapp.processEvents()

        # 1. Standalone pill-opened Save Strip left open across reset.
        feed(_linked_update("h1-pill"))
        tw.list.repaint()
        qapp.processEvents()
        _, laid, at = tw.list.drawn[0]
        orig_row = laid.rows[0]
        _send_hover(
            tw.list,
            orig_row.rectangles(5, 8)[0]
            .translated(at.x(), at.y() + orig_row.top)
            .center(),
        )
        qapp.processEvents()
        assert tw.list._actions.pill is not None and tw.list._actions.pill.isVisible()
        tw.list._actions.pill.buttons[LineActionKey.SAVE].click()
        qapp.processEvents()
        pill_strip = tw.save_strip
        assert pill_strip is not None and pill_strip.isVisible()

        coordinator.begin_listening_session()
        qapp.processEvents()
        assert tw.save_strip is None
        assert pill_strip._is_closed and not pill_strip.isVisible()

        feed(_simple_update("h1-fresh-1", "第三轮", "Fresh 1"))
        qapp.processEvents()
        # Drive late edit/save/close attempts against the old strip reference.
        pill_strip.open_inline_edit()
        pill_strip.edit_original.setText("stale pill edit")
        pill_strip._apply_inline_edit()
        pill_strip.saved.emit(pill_strip.state.build_save_payload())
        pill_strip.closed.emit()
        qapp.processEvents()
        assert tw.transcript.edits == {}
        assert tw.transcript.scroll.following
        feed(_simple_update("h1-fresh-2", "第四轮", "Fresh 2"))
        qapp.processEvents()
        assert tw.transcript.scroll.following

        # 2. Standalone drag-opened Save Strip left open across reset.
        first_line = tw.transcript.all_lines[0]
        second_line = tw.transcript.all_lines[-1]
        drag_strip = tw.open_save_strip_for_selection(
            first_line.key, 0, second_line.key, len(second_line.rows[0].text)
        )
        qapp.processEvents()
        assert drag_strip is not None and tw.save_strip is drag_strip

        coordinator.begin_listening_session()
        qapp.processEvents()
        assert tw.save_strip is None
        assert drag_strip._is_closed and not drag_strip.isVisible()

        feed(_simple_update("h1-fresh-3", "第五轮", "Fresh 3"))
        qapp.processEvents()
        drag_strip.open_inline_edit()
        drag_strip.edit_original.setText("stale drag edit")
        drag_strip._apply_inline_edit()
        drag_strip.saved.emit(drag_strip.state.build_save_payload())
        qapp.processEvents()
        assert tw.transcript.edits == {}
        assert tw.transcript.scroll.following

        # 3. SidePanel Adjust Save Strip left open across reset.
        panel.refresh()
        qapp.processEvents()
        panel_line = panel.model.all_lines[0]
        panel.canvas.save_line(panel_line)
        qapp.processEvents()
        panel._adjust_saved_line(panel_line)
        qapp.processEvents()
        adjust_strip = panel.save_strip
        assert adjust_strip is not None and panel.save_strip is adjust_strip

        coordinator.begin_listening_session()
        qapp.processEvents()
        panel.refresh()
        assert panel.save_strip is None
        assert adjust_strip._is_closed and not adjust_strip.isVisible()

        feed(_simple_update("h1-fresh-4", "第六轮", "Fresh 4"))
        panel.refresh()
        qapp.processEvents()
        adjust_strip.open_inline_edit()
        adjust_strip.edit_original.setText("stale adjust edit")
        adjust_strip._apply_inline_edit()
        adjust_strip.saved.emit(adjust_strip.state.build_save_payload())
        qapp.processEvents()
        assert not panel.model.has_edits()
        assert tw.transcript.edits == {}
        assert panel.model.scroll.following
    finally:
        transcripts.close()
        windows.close()
        clips.close()
        if hist is not None:
            hist.close()


def test_history_session_page_retains_hover_links_in_on_hover_mode_without_audio(
    qapp: QApplication,
) -> None:
    """Untimed History SessionPage must retain hover link spans in On hover mode
    without painting permanent marks, while Off drops links and Arrows keeps both."""
    import json

    archive = history_archive()
    header = SessionHeader(
        "sess-m1",
        NOW.isoformat(),
        (NOW + timedelta(minutes=5)).isoformat(),
        "video",
        "Video",
        "zh,en",
        "Lesson",
        "",
        True,
    )
    archive.add_session(header)
    disjoint_links = json.dumps(
        [
            {"original": [5, 8], "translation": [16, 27], "key": True},
            {"original": [5, 8], "translation": [40, 44], "key": True},
        ]
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                1,
                NOW.isoformat(),
                SAMPLE_ORIG,
                SAMPLE_TRANS,
                spoken_language="zh",
                links_json=disjoint_links,
            ),
            SessionLine(
                header.id,
                2,
                (NOW + timedelta(seconds=5)).isoformat(),
                SAMPLE_ORIG,
                SAMPLE_TRANS,
                spoken_language="zh",
                links_json=disjoint_links,
            ),
        ],
    )
    archive.edit_line(
        header.id,
        2,
        "我们明天去书店。",
        "We are going to the bookstore tomorrow.",
        (NOW + timedelta(seconds=10)).isoformat(),
    )
    learner = chinese_tools()
    base_look = CaptionLook(
        word_links=WordLinks.ARROWS,
        said_in_link_colours=True,
        translation_in_link_colours=True,
    )
    try:
        for mode in (WordLinks.HOVER, WordLinks.OFF, WordLinks.ARROWS):
            page = SessionPage(
                archive,
                header,
                now=NOW,
                zone=QTimeZone.utc(),
                look=replace(base_look, word_links=mode),
                learner=learner,
            )
            try:
                page.resize(1040, 540)
                page.show()
                qapp.processEvents()
                canvas = page.transcript
                canvas.repaint()
                line0, laid0, at0 = canvas.drawn[0]
                line1, _, _ = canvas.drawn[1]
                orig_row, trans_row = laid0.rows[0], laid0.rows[1]
                orig_box = orig_row.rectangles(5, 8)[0].translated(
                    at0.x(), at0.y() + orig_row.top
                )
                lib_box = trans_row.rectangles(20, 27)[0].translated(
                    at0.x(), at0.y() + trans_row.top
                )
                read_box = trans_row.rectangles(40, 44)[0].translated(
                    at0.x(), at0.y() + trans_row.top
                )

                # Edited line must never carry stale links in any mode.
                assert line1.rows[0].links == ()

                _hover_row_margin(canvas)
                base_img = _render_image(canvas)
                _send_hover(canvas, orig_box.center())
                qapp.processEvents()
                fwd_img = _render_image(canvas)
                _send_hover(canvas, lib_box.center())
                qapp.processEvents()
                rev_img = _render_image(canvas)

                lib_diff = _rect_diff_pixels(
                    base_img,
                    fwd_img,
                    int(lib_box.left()) - 2,
                    int(lib_box.top()),
                    int(lib_box.right()) + 2,
                    int(lib_box.bottom()),
                )
                read_diff = _rect_diff_pixels(
                    base_img,
                    fwd_img,
                    int(read_box.left()) - 2,
                    int(read_box.top()),
                    int(read_box.right()) + 2,
                    int(read_box.bottom()),
                )
                rev_diff = _rect_diff_pixels(
                    base_img,
                    rev_img,
                    int(orig_box.left()) - 2,
                    int(orig_box.top()),
                    int(orig_box.right()) + 2,
                    int(orig_box.bottom()),
                )
                permanent_link_marks = [
                    m for m in canvas.marks(line0, 0) if m[2].hasProperty(LINK_MARK)
                ]

                if mode is WordLinks.OFF:
                    assert line0.rows[0].links == ()
                    assert not permanent_link_marks
                    assert lib_diff == 0 and read_diff == 0 and rev_diff == 0
                elif mode is WordLinks.HOVER:
                    assert len(line0.rows[0].links) == 2
                    assert not permanent_link_marks, (
                        "On hover mode must not paint permanent link marks"
                    )
                    assert lib_diff > 10 and read_diff > 10, (
                        f"On hover mode must highlight both disjoint targets: lib={lib_diff} read={read_diff}"
                    )
                    assert rev_diff > 10, (
                        f"On hover reverse hover must highlight original: rev={rev_diff}"
                    )
                else:
                    assert len(line0.rows[0].links) == 2
                    assert len(permanent_link_marks) == 2
                    assert lib_diff > 10 and read_diff > 10 and rev_diff > 10
            finally:
                page.close()
                page.deleteLater()
    finally:
        archive.close()


def test_whitespace_in_linked_phrase_highlights_link_without_lookup_or_word_click(
    qapp: QApplication,
) -> None:
    """Hovering/clicking whitespace or punctuation inside a multi-word linked phrase
    must highlight the link without opening/pinning lookup or blocking line clicks."""
    learner = chinese_tools()
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=learner)
    card = windows.card
    assert card is not None
    look = CaptionLook(
        word_links=WordLinks.ARROWS,
        said_in_link_colours=True,
        translation_in_link_colours=True,
    )
    phrase_links = (
        ((5, 8), (16, 27), True),  # "图书馆" <-> "the library" (space at index 19)
        ((8, 10), (40, 45), True),  # "看书" <-> "read." (punctuation at index 44)
    )
    transcript = Transcript(APP, EN, mic=MIC)
    transcript.apply(_linked_update("m2-line", links=phrase_links))
    tw = TranscriptWindow(
        "video",
        transcript,
        SourceLabel("Video", "#4dd0e1"),
        TranscriptChoices(),
        learner=learner,
        card=card,
        theme=_theme(True),
        look=look,
    )
    word_click_flags: list[bool] = []
    tw.list.line_clicked.connect(
        lambda _k: word_click_flags.append(tw.list._input.last_click_was_word)
    )
    try:
        tw.resize(780, 260)
        tw.show()
        qapp.processEvents()
        canvas = tw.list
        canvas.repaint()
        _, laid, at = canvas.drawn[0]
        orig_row, trans_row = laid.rows[0], laid.rows[1]
        orig_box = orig_row.rectangles(5, 8)[0].translated(
            at.x(), at.y() + orig_row.top
        )
        space_pos = (
            trans_row.rectangles(19, 20)[0]
            .translated(at.x(), at.y() + trans_row.top)
            .center()
        )
        punct_pos = (
            trans_row.rectangles(44, 45)[0]
            .translated(at.x(), at.y() + trans_row.top)
            .center()
        )

        _hover_row_margin(canvas)
        base_img = _render_image(canvas)
        for label, pos in (("space", space_pos), ("punct", punct_pos)):
            _send_hover(canvas, pos)
            qapp.processEvents()
            hover_img = _render_image(canvas)
            assert canvas.hovered is None, f"{label}: must not set learner word hit"
            assert canvas.cursor().shape() == Qt.CursorShape.PointingHandCursor
            assert hover_img != base_img, f"{label}: must still highlight linked spans"

            word_click_flags.clear()
            _send_click(canvas, pos)
            qapp.processEvents()
            assert not card.pinned, f"{label}: click must not pin lookup card"
            assert word_click_flags == [False], (
                f"{label}: click must not set _last_click_was_word (blocks History playback)"
            )

            _send_double_click(canvas, pos)
            qapp.processEvents()
            assert not canvas.hasSelectedText(), (
                f"{label}: double-click must not select the full link phrase as a word"
            )

        # Genuine word ("图书馆") still sets hovered, pins lookup card, and marks word click.
        _send_hover(canvas, orig_box.center())
        qapp.processEvents()
        assert canvas.hovered is not None
        word_click_flags.clear()
        _send_click(canvas, orig_box.center())
        qapp.processEvents()
        assert card.pinned
        assert word_click_flags == [True]
        card.close_card()
    finally:
        tw.close()
        tw.deleteLater()
        windows.close()


def test_find_fields_and_filters_clear_on_new_session_but_persist_mid_session(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Resetting a session must clear Find text, cached status, and model filters in
    both TranscriptWindow (including lazily built search) and SidePanel, while
    preserving an active Find across mid-session source additions/switches."""
    learner = chinese_tools()
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=learner)
    transcripts = Transcripts(
        windows, None, learner=learner, areas=lambda: [AREA], clock=lambda: NOW
    )
    clips = ClipRecorder(ClipStore(tmp_path / "clips_m3.db"))
    coordinator = SessionRecordingCoordinator(
        windows=windows,
        transcripts=transcripts,
        clips=clips,
        history=None,
        session_audio=None,
        sync_mic=lambda: None,
        is_capturing=lambda _src: True,
    )
    try:
        coordinator.begin_listening_session()
        windows.set_captioned([("app", APP)])
        cap = windows.windows["app"]
        transcripts.apply(_linked_update("m3-1"))
        cap.controls["transcript"].trigger()
        panel = transcripts.side_panels.shown[cap]
        panel.select_tab("transcript")
        transcripts.show("app")
        tw = transcripts.shown["app"]
        tw._strip.build_secondary_controls()
        qapp.processEvents()

        # Also check a standalone TranscriptWindow with deferred (not-yet-built) search.
        deferred_tw = TranscriptWindow(
            "deferred",
            Transcript(APP, EN, mic=MIC),
            SourceLabel("Deferred", "#4dd0e1"),
            TranscriptChoices(),
            defer_secondary_controls=True,
        )
        try:
            assert not hasattr(deferred_tw, "search")
            deferred_tw.reset_transcript(Transcript(APP, EN, mic=MIC))
        finally:
            deferred_tw.close()
            deferred_tw.deleteLater()

        tw.search.setText("图书馆")
        panel.search.setText("图书馆")
        qapp.processEvents()
        assert len(tw.transcript.lines) == 1
        assert len(panel.model.lines) == 1
        assert panel.search_status.isVisible()

        # Mid-session source addition (enabling MIC/You) and source switch must preserve active Find!
        cap.set_show_mic(True)
        transcripts.apply(_simple_update("m3-mic", "别的", "Other", MIC))
        qapp.processEvents()
        panel.select_source(APP)
        qapp.processEvents()
        assert tw.search.text() == "图书馆"
        assert panel.search.text() == "图书馆"
        assert panel.model.search_pattern is not None
        assert len(panel.model.lines) == 1
        panel.select_source(None)
        qapp.processEvents()
        assert panel.search.text() == "图书馆"
        assert len(panel.model.lines) == 1

        # New session start clears both Find inputs, cached status, and model filters.
        coordinator.begin_listening_session()
        qapp.processEvents()
        panel.refresh()
        assert tw.search.text() == ""
        assert tw.transcript.search_pattern is None
        assert panel.search.text() == ""
        assert panel.model.search_pattern is None
        assert panel.model._matching is None
        assert not panel.search_status.isVisible()
        assert panel.search_status.text() == ""

        # Unrelated fresh caption is immediately visible in both views.
        transcripts.apply(_simple_update("m3-fresh", "第三轮", "Fresh caption"))
        panel.refresh()
        qapp.processEvents()
        assert [ln.caption_id for ln in tw.transcript.lines] == [CaptionId("m3-fresh")]
        assert [ln.caption_id for ln in panel.model.lines] == [CaptionId("m3-fresh")]
    finally:
        transcripts.close()
        windows.close()
        clips.close()


type _Session = tuple[
    CaptionWindows,
    Transcripts,
    SessionRecordingCoordinator,
    Callable[[CaptionUpdate], None],
]


@pytest.fixture(params=[False, True], ids=["history-off", "history-on"])
def live_session(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[_Session]:
    rules = Retention(KeepFor.FOREVER)
    history = (
        caption_archive(
            lambda: history_archive(rules=rules),
            rules=rules,
            now=lambda: NOW,
            enabled=True,
        )
        if request.param
        else None
    )
    learner = chinese_tools()
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=learner)
    transcripts = Transcripts(
        windows, None, learner=learner, areas=lambda: [AREA], clock=lambda: NOW
    )
    clips = ClipRecorder(ClipStore(tmp_path / "clips.db"))
    coordinator = SessionRecordingCoordinator(
        windows=windows,
        transcripts=transcripts,
        clips=clips,
        history=history,
        session_audio=None,
        sync_mic=lambda: None,
        is_capturing=lambda _src: True,
    )

    def feed(update: CaptionUpdate) -> None:
        if history is not None:
            history(update)
        transcripts.apply(update)

    try:
        coordinator.begin_listening_session()
        windows.set_captioned([("app", APP)])
        yield windows, transcripts, coordinator, feed
    finally:
        transcripts.close()
        windows.close()
        clips.close()
        if history is not None:
            history.close()


def _span(canvas: CaptionLineCanvas, row: int, start: int, end: int) -> QRectF:
    _, laid, at = canvas.drawn[0]
    band = laid.rows[row]
    return band.rectangles(start, end)[0].translated(at.x(), at.y() + band.top)


def _click_save(canvas: CaptionLineCanvas) -> None:
    QApplication.processEvents()
    canvas.repaint()
    _send_hover(canvas, _span(canvas, 0, 5, 8).center())
    QApplication.processEvents()
    assert canvas._actions.pill is not None and canvas._actions.pill.isVisible()
    button = canvas._actions.pill.buttons[LineActionKey.SAVE]
    assert button.isVisible() and button.isEnabled()
    button.click()


@pytest.mark.parametrize("reopen", [False, True], ids=["open", "reopen"])
def test_ended_study_cannot_adjust_a_new_session(
    qapp: QApplication, live_session: _Session, reopen: bool
) -> None:
    windows, transcripts, coordinator, feed = live_session
    quit_action = QAction("Quit")
    hub = MainWindow(quit_action)
    hub.add_page("home", "Home", QWidget(), place=None)
    hub.resize(1100, 680)
    hub.show()
    try:
        feed(_linked_update("oldStudy"))
        old_edits = transcripts.transcripts["app"].edits
        assert transcripts.side_panels.open_study(hub, "app")
        panel = transcripts.side_panels.shown[windows.windows["app"]]
        panel.tabs["transcript"].click()
        _click_save(panel.canvas)
        assert panel.save_strip is not None and panel.save_strip.isVisible()
        assert not windows.saved_occurrences.entries
        panel.save_strip.save_button.click()
        qapp.processEvents()
        [(vocabulary, sentence_id)] = windows.saved_occurrences.entries.values()
        saved = vocabulary.sentence(sentence_id)
        assert saved is not None and saved.original == SAMPLE_ORIG
        panel.tabs["saved"].click()
        qapp.processEvents()
        button = panel.saved_cards[0].adjust_button
        assert button is not None and button.isVisible()
        button.click()
        strip = panel.save_strip
        assert strip is not None and strip.isVisible()
        windows.set_captioned([])
        qapp.processEvents()
        assert hub.current == "study" and panel.isVisible()
        if reopen:
            strip.cancel()
            assert panel.save_strip is None

        coordinator.begin_listening_session()
        windows.set_captioned([("app", APP)])
        feed(_simple_update("newStudy", "第三轮", "New study"))
        transcripts.show("app")
        fresh = transcripts.shown["app"]
        assert not fresh.transcript.edits
        if reopen and isValid(button):
            button.click()  # deliver even before Qt processes the deferred deletes
        stale = panel.save_strip or strip
        closed = not isValid(stale) or stale._is_closed
        if isValid(stale):
            stale.edit_button.click()
            stale.edit_original.setText("edited in ended view")
            stale.edit_apply_button.click()
            stale.save_button.click()
        qapp.processEvents()
        fresh.list.repaint()
        assert fresh.transcript.edits == {}
        assert fresh.transcript.edits is not old_edits
        assert closed and not windows.saved_occurrences.entries
        assert vocabulary.sentence(sentence_id) == saved
        assert not isValid(strip) or strip._is_closed
        assert not isValid(panel) or panel.save_strip is None
        assert [
            (line.caption_id, line.rows[0].text) for line, _, _ in fresh.list.drawn
        ] == [("newStudy", "第三轮")]
    finally:
        hub.close()
        hub.deleteLater()


@pytest.mark.parametrize(
    "route", ["before-delete", "after-delete", "remove-source", "reuse-key"]
)
def test_delayed_vocabulary_save_after_source_closes(
    qapp: QApplication, live_session: _Session, route: str
) -> None:
    windows, transcripts, coordinator, feed = live_session
    yue = Language("yue")
    line = replace(_linked_update("delayed"), language=yue, languages_heard=(yue,))
    feed(line)
    assert transcripts.learner is not None
    vocabulary = transcripts.learner.of(yue).vocabulary
    queue: list[Callable[[Vocabulary | None], None]] = []

    def defer(language: str | None, keep: Callable[[Vocabulary | None], None]) -> None:
        assert language == yue
        queue.append(keep)

    windows.sentence_vocabulary = defer
    bookmarks = windows.saved_occurrences

    def confirm() -> Callable[[Vocabulary | None], None]:
        shown = transcripts.shown["app"]
        shown.resize(760, 480)
        _click_save(shown.list)
        assert shown.save_strip is not None and shown.save_strip.isVisible()
        shown.save_strip.save_button.click()
        assert len(queue) == len(bookmarks.pending) == 1
        return queue.pop()

    transcripts.show("app")
    old = transcripts.shown["app"]
    complete = confirm()
    if route == "remove-source":
        windows.set_captioned([("app", APP), ("mic", MIC)])
        windows.set_captioned([("mic", MIC)])
    else:
        windows.set_captioned([])
    assert "app" not in transcripts.shown
    if route != "before-delete":
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not isValid(old)
    if route == "remove-source":
        complete(vocabulary)
        assert not vocabulary.sentences and not bookmarks.entries
        windows.set_captioned([("app", APP), ("mic", MIC)])
        transcripts.show("app")
        retry = confirm()
    else:
        coordinator.begin_listening_session()
        windows.set_captioned([("app", APP)])
        transcripts.show("app")
        feed(line if route == "reuse-key" else _simple_update("fresh", "第三轮"))
        if route == "reuse-key":
            retry = confirm()
        assert isValid(old) == (route == "before-delete")
        complete(vocabulary)
        assert not vocabulary.sentences and not bookmarks.entries
        if route != "reuse-key":
            assert not bookmarks.pending
            return
    assert len(bookmarks.pending) == 1
    complete(vocabulary)  # a duplicate delivery cannot consume the retry
    assert len(bookmarks.pending) == 1 and not vocabulary.sentences
    retry(vocabulary)
    assert not bookmarks.pending
    assert len(vocabulary.sentences) == len(bookmarks.entries) == 1


def _link_look(light: bool, opacity: float = 1.0) -> CaptionLook:
    look = CaptionLook(
        panel="dark",
        opacity=opacity,
        word_links=WordLinks.ARROWS,
        said_in_link_colours=True,
        translation_in_link_colours=True,
    )
    return (
        replace(
            look,
            panel="light",
            background=LIGHT_PANEL,
            original=LIGHT_TEXT,
            translation="#7a4d00",
        )
        if light
        else look
    )


def _check_link_pixels(
    canvas: CaptionLineCanvas,
    *,
    light: bool,
    glass: QWidget | None = None,
    multi: bool = False,
    phrase: bool = False,
) -> None:
    """Read each ink run separately after Qt composites the actual grab on opaque video."""
    QApplication.processEvents()
    canvas.repaint()
    boxes = {"source": _span(canvas, 0, 5, 8), "library": _span(canvas, 1, 20, 27)}
    if multi or phrase:
        boxes["the"] = _span(canvas, 1, 16, 19)
    if multi:
        boxes["read"] = _span(canvas, 1, 40, 44)
    host = glass or canvas
    offset = canvas.mapTo(host, QPoint())
    _hover_row_margin(canvas)
    before = host.grab().toImage()
    for target in ("source", "library", "read") if multi else ("source", "library"):
        _send_hover(canvas, boxes[target].center())
        QApplication.processEvents()
        assert canvas.hovered or canvas._input.hovered_link
        grab = host.grab().toImage()
        scale = grab.devicePixelRatio()
        if glass is not None:
            point = (offset + QPoint(6, 6)) * scale
            assert grab.pixelColor(point).alpha() == round(
                canvas._state.panel_opacity * 255
            )
        for video in ("#000000", "#ffffff"):
            frame = QImage(grab.size(), QImage.Format.Format_ARGB32_Premultiplied)
            frame.setDevicePixelRatio(scale)
            frame.fill(QColor(video))
            with QPainter(frame) as painter:
                painter.drawImage(0, 0, grab)
            for name, box in boxes.items():
                # Reverse hover follows only the links touching that translated word.
                if target == "library" and name == "read":
                    continue
                if target == "read" and name not in ("source", "read"):
                    continue
                device = box.translated(offset)
                assert (
                    _rect_diff_pixels(
                        before,
                        grab,
                        int(device.left() * scale),
                        int(device.top() * scale),
                        int(device.right() * scale),
                        int(device.bottom() * scale),
                    )
                    > 3
                ), f"{target} did not highlight {name}"
                value, fg, bg = _sample_span_contrast(
                    frame,
                    int((device.left() + 2) * scale),
                    int((device.top() + 3) * scale),
                    int((device.right() - 1) * scale),
                    int((device.bottom() - 3) * scale),
                    light=light,
                )
                assert value >= AA_TEXT, (
                    f"{target} -> {name} over {video}: {fg} on {bg} = {value:.3f}:1"
                )


@pytest.mark.parametrize("light", [False, True], ids=["dark", "light"])
@pytest.mark.parametrize("opacity", [0.58, 0.88, 1.0])
def test_docked_glass_link_contrast(
    qapp: QApplication, light: bool, opacity: float
) -> None:
    learner = chinese_tools()
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=learner)
    windows.set_labels({APP: SourceLabel("Video", "#4dd0e1")}, "You")
    look = _link_look(light, opacity)
    windows.set_look(look)
    transcripts = Transcripts(
        windows, None, learner=learner, areas=lambda: [AREA], clock=lambda: NOW
    )
    try:
        windows.set_captioned([("app", APP)])
        cap = windows.windows["app"]
        cap.setGeometry(80, 480, 720, 320)
        transcripts.apply(_linked_update("glass"))
        cap.controls["transcript"].trigger()
        panel = transcripts.side_panels.shown[cap]
        panel.set_theme(_theme(not light))
        panel.follow_look(look)
        panel.select_tab("transcript")
        panel.resize(360, 400)
        panel.show()
        panel.refresh()
        expected_opacity = max(opacity, 0.95 if light else 0.88)
        assert (
            panel.docked_glass
            and panel.canvas._state.panel_opacity
            == pytest.approx(expected_opacity, abs=0.005)
        )
        # Sample the fully opened page, independently of the animation clock.
        panel.dock_reveal.setCurrentTime(panel.dock_reveal.duration())
        assert panel.graphicsEffect() is None
        _check_link_pixels(panel.canvas, light=light, glass=panel)
    finally:
        transcripts.close()
        windows.close()


@pytest.mark.parametrize("light", [False, True], ids=["dark", "light"])
@pytest.mark.parametrize(
    "state", ["plain", "focus", "selected", "karaoke", "both", "soft"]
)
def test_multi_link_contrast_with_overlays(
    qapp: QApplication, light: bool, state: str
) -> None:
    links = (
        SAMPLE_LINKS[0],
        ((5, 8), (16, 27), True),
        SAMPLE_LINKS[2],
        ((5, 8), (40, 44), True),
    )
    transcript = Transcript(APP, EN, mic=MIC)
    transcript.apply(_linked_update("multi", links=links))
    theme, look = _theme(not light), _link_look(light)
    if state == "soft":
        look = replace(look, contrast=-100)
    window = TranscriptWindow(
        "video",
        transcript,
        SourceLabel("Video", "#4dd0e1"),
        TranscriptChoices(),
        theme=theme,
        look=look,
    )
    try:
        window.resize(780, 300)
        window.show()
        window.set_theme(theme)
        canvas = window.list
        canvas.set_look(look)
        qapp.processEvents()
        key = transcript.lines[0].key
        if state == "focus":
            canvas.focused_line = key
        if state in ("selected", "both"):
            canvas._input.select_all()
            assert canvas.hasSelectedText()
        if state in ("karaoke", "both"):
            canvas.said_now = {
                key: [
                    Words(RowKind.ORIGINAL, 0, 5, 8),
                    Words(RowKind.TRANSLATION, 0, 20, 27),
                ]
            }
        _check_link_pixels(canvas, light=light, multi=True)
    finally:
        window.close()
        window.deleteLater()


@pytest.mark.parametrize("light", [False, True], ids=["dark", "light"])
@pytest.mark.parametrize("mode", [WordLinks.ARROWS, WordLinks.HOVER])
def test_timed_history_link_contrast_during_playback(
    qapp: QApplication, light: bool, mode: WordLinks
) -> None:
    archive = history_archive()
    header = SessionHeader(
        "timed",
        NOW.isoformat(),
        (NOW + timedelta(minutes=2)).isoformat(),
        "video",
        "Video",
        "zh,en",
        "Lesson",
        "",
        True,
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                1,
                NOW.isoformat(),
                SAMPLE_ORIG,
                SAMPLE_TRANS,
                spoken_language="zh",
                start_ms=0,
                end_ms=250,
                links_json=json.dumps(
                    [{"original": [5, 8], "translation": [16, 27], "key": True}]
                ),
                words_json=json.dumps(
                    [{"original": [5, 8], "start_ms": 0, "end_ms": 200}]
                ),
            )
        ],
    )
    speaker = _SpySpeaker()
    now = 0.0
    footer = SessionPlayback(
        _silent_session(250), speaker, lambda *_: None, clock=lambda: now
    )
    learner = chinese_tools()
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=learner)
    page = SessionPage(
        archive,
        header,
        now=NOW,
        zone=QTimeZone(b"UTC"),
        learner=learner,
        card=windows.card,
        look=replace(_link_look(light), word_links=mode),
        playback=footer,
    )
    try:
        page.resize(920, 480)
        page.set_theme(_theme(not light))
        page.show()
        qapp.processEvents()
        footer.play.click()
        assert speaker.load is not None and speaker.sounding is not None
        blocks = speaker.load()
        try:
            pcm, rate = next(blocks)
            speaker.sounding(now, len(pcm) / (2 * rate))
            now = 0.05
            footer._advance_playhead()
            item = page.transcript.item(0)
            assert item.data(PLAYING_WORD_ROLE) == (5, 8)
            _check_link_pixels(page.transcript, light=light, phrase=True)
            footer.play.click()
            now += 1.0
            footer._advance_playhead()
            assert item.data(PLAYING_WORD_ROLE) == (5, 8)
        finally:
            if isinstance(blocks, Generator):
                blocks.close()
    finally:
        footer.stop()
        page.close()
        page.deleteLater()
        windows.close()
        archive.close()
