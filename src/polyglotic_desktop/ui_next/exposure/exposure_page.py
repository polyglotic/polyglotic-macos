"""Standalone Progress Language Exposure Tracker page."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QEnterEvent,
    QHideEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.ui_next.exposure.home_exposure_card import ExposureBar
from polyglotic_desktop.ui_next.exposure.trend_chart import ComprehensionTrendChart
from polyglotic_desktop.ui_next.exposure.widgets import (
    HEATMAP_COLS as _HEATMAP_COLS,
)
from polyglotic_desktop.ui_next.exposure.widgets import (
    ActivityHeatmapWidget,
    _ElidedLabel,
    _LegendSwatches,
    _StackedBar,
    _SwatchDot,
)
from polyglotic_desktop.ui_next.kit import controls, form, style
from polyglotic_desktop.ui_next.kit.list_chrome import clear_layout as _clear_layout
from polyglotic_desktop.ui_next.views.exposure import (
    GRADUATE_THRESHOLD,
    CategoryShare,
    DepthBand,
    ExposureHero,
    ExposureHighlightItem,
    ExposureRange,
    ExposureView,
    FamiliaritySummary,
    LanguageOverview,
    ListeningSummary,
    RisingExposures,
    format_duration,
    listening_summary_for,
    should_show_listening_summary,
)
from polyglotic_desktop.ui_next.views.exposure_heatmap import ActivityHeatmap


def _tr(text: str) -> str:
    return QApplication.translate("Exposure", text)


class _Divider(QWidget):
    """Theme-reactive 1 px horizontal rule painted from the live BORDER token."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("exposure.lens.divider")
        self.setFixedHeight(1)

    def paintEvent(self, _event: QPaintEvent) -> None:
        QPainter(self).fillRect(self.rect(), QColor(style.current()["BORDER"]))


class _LineSwatch(QWidget):
    """Tiny theme-reactive horizontal line swatch for the trend chart legend."""

    def __init__(self, token: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._token = token
        self.setFixedSize(14, 10)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(style.current()[self._token]))
        painter.drawRoundedRect(0, 4, self.width(), 2, 1.0, 1.0)
        painter.end()


class _HighlightWordRow(QWidget):
    """Clickable, hoverable highlight row with distinct headword and gloss."""

    hovered = Signal(object, object)
    unhovered = Signal(object)
    clicked = Signal(object, object)

    def __init__(
        self, item: ExposureHighlightItem, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.item = item
        self._hovered = False
        self.setObjectName(f"exposure.word.{item.entry_id}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        meaning = item.meaning.strip()
        full_tip = f"{item.headword} — {meaning}" if meaning else item.headword
        self.setToolTip(full_tip)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(8)
        self.headword_label = QLabel(item.headword, self)
        self.headword_label.setObjectName("ExposureHeadword")
        self.headword_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.headword_label.setToolTip(full_tip)
        self.headword_label.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred
        )
        layout.addWidget(self.headword_label, 0)

        self.gloss_label: _ElidedLabel | None = None
        if meaning:
            gloss = _ElidedLabel(meaning, "ExposureGloss", self)
            gloss.setCursor(Qt.CursorShape.PointingHandCursor)
            gloss.setToolTip(full_tip)
            layout.addWidget(gloss, 1)
            self.gloss_label = gloss
        else:
            layout.addStretch(1)

    def enterEvent(self, event: QEnterEvent) -> None:
        self._hovered = True
        self.update()
        self.hovered.emit(self.item, self)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = False
        self.update()
        self.unhovered.emit(self)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() is Qt.MouseButton.LeftButton:
            self.clicked.emit(self.item, self)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:
        if not self._hovered:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        wash = QColor(style.current()["SURFACE_2"])
        painter.setBrush(wash)
        painter.drawRoundedRect(self.rect(), 6.0, 6.0)
        painter.end()


def _diet_label(bucket: str) -> str:
    return {
        "video": _tr("Video"),
        "streams": _tr("Streams"),
        "audio": _tr("Audio"),
    }.get(bucket, _tr("Other"))


def _depth_label(key: str) -> str:
    return {
        "core_500": _tr("Core {top}").format(top=500),
        "everyday_2k": _tr("Everyday {top}K").format(top=2),
        "media_5k": _tr("Media {top}K").format(top=5),
        "beyond_5k": _tr("Beyond {top}K").format(top=5),
    }.get(key, key)


def _set_text(widget: controls.Measured, text: str) -> None:
    if widget.text() != text:
        widget.setText(text)


def _set_visible(widget: QWidget, visible: bool) -> None:
    if widget.isHidden() == visible:
        widget.setVisible(visible)


def _scaled_label(
    text: str, name: str, role: str, scale: float, *, min_pt: int, wrap: bool = False
) -> controls.Measured:
    widget = form.note(text, name, role, wrap=wrap)
    widget.setMinimumWidth(0)
    font = widget.font()
    font.setPointSize(max(min_pt, round(style.DEFAULT_POINTS * scale)))
    font.setBold(True)
    widget.setFont(font)
    return widget


class ExposurePage(QScrollArea):
    """Dedicated Progress page displaying comprehension lens, rhythm, and depth."""

    range_changed = Signal(str)
    language_changed = Signal(str)
    language_selected = Signal(str)
    save_requested = Signal(str)
    known_requested = Signal(str)
    word_hovered = Signal(object, object)
    word_unhovered = Signal(object)
    word_clicked = Signal(object, object)
    highlights_cleared = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("exposure_page")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self._span = ExposureRange.MONTH
        self._updating_languages = False
        self._last_lang_names: dict[str, str] = {}
        self._last_languages_key: tuple[tuple[tuple[str, str], ...], str] | None = None
        self._depth_rows: list[
            tuple[controls.Measured, ExposureBar | None, controls.Measured]
        ] = []
        self._diet_rows: list[
            tuple[controls.Measured, ExposureBar | None, controls.Measured]
        ] = []
        self._diet_is_summary: bool | None = None

        body = form.named(QWidget(self), "exposure_page.body")
        self._root = form.column(body, margins=(24, 20, 24, 24), spacing=16)
        self._root.addLayout(self._build_header())

        self._empty_card = self._card(
            _tr("Your exposure starts with your next session"),
            subtitle=_tr(
                "Input hours, words heard, your {weeks}-week activity map, and new "
                "words appear here automatically as you listen."
            ).format(weeks=_HEATMAP_COLS),
            key="exposure.empty",
        )
        self._root.addWidget(self._empty_card)

        self._content = QWidget(body)
        content_layout = form.column(self._content, spacing=16)
        self._languages_box = QWidget(self._content)
        self._languages_row = form.row(spacing=12)
        self._languages_box.setLayout(self._languages_row)
        self._languages_box.hide()

        self._radar_box = QWidget(self._content)
        radar_outer = form.row(spacing=12)
        self._radar_box.setLayout(radar_outer)
        self._graduate_list = form.column(spacing=6)
        self._graduate_card = self._card(
            _tr("Ready to graduate?"), self._graduate_list, key="exposure.rising"
        )
        self._graduate_card.setToolTip(
            _tr("Words heard {count}+ times that are not yet marked known.").format(
                count=GRADUATE_THRESHOLD
            )
        )
        self._rising_card = self._graduate_card
        self._first_list = form.column(spacing=6)
        self._first_card = self._card(
            _tr("Recent fresh encounters"), self._first_list, key="exposure.first_time"
        )
        self._first_card.setToolTip(
            _tr("Newly heard words from your most recent sessions.")
        )
        radar_outer.addWidget(self._graduate_card, 1)
        radar_outer.addWidget(self._first_card, 1)

        depth_diet = QHBoxLayout()
        depth_diet.setSpacing(12)
        self._depth_list = form.column(spacing=8)
        self._depth_card = self._card(
            _tr("Vocabulary depth"),
            self._depth_list,
            subtitle=_tr("Coverage of the most common words you've met"),
            key="exposure.bands",
        )
        self._diet_list = form.column(spacing=8)
        self._topics_label = form.note("", "exposure.topics", "Dim")
        self._topics_label.setMinimumWidth(0)
        self._diet_card = self._card(
            _tr("Immersion diet"),
            self._diet_list,
            self._topics_label,
            key="exposure.categories",
        )
        depth_diet.addWidget(self._depth_card, 1)
        depth_diet.addWidget(self._diet_card, 1)

        form.fill(
            content_layout,
            self._build_comprehension_lens(),
            self._languages_box,
            self._build_heatmap_card(),
            self._radar_box,
            controls.label(_tr("Deeper details"), "CardTitle"),
            self._card(
                _tr("Comprehension & input trend"),
                self._build_trend_legend(),
                self._build_trend_chart(),
                key="exposure.trend",
            ),
            depth_diet,
        )
        form.fill(self._root, self._content, 1)
        self.setWidget(body)
        # QScrollArea.setWidget() forces autoFillBackground(True), painting a
        # white palette sheet over dark themes once embedded or scrolled.
        for widget in (self.viewport(), body, self._content):
            widget.setAutoFillBackground(False)
        self._bound = self._make_bound()

    def _make_bound(self) -> form.Bound[tuple[ExposureView, dict[str, str]]]:
        return (
            form.Bound[tuple[ExposureView, dict[str, str]]]()
            .on(
                lambda s: (
                    s[0].hero.all_time_seconds <= 0
                    and s[0].hero.unique_words_met == 0
                    and s[0].hero.words_heard == 0
                ),
                self._set_empty,
            )
            .on(lambda s: s[0].familiarity, self._update_familiarity)
            .on(lambda s: s[0].hero, self._update_hero)
            .on(
                lambda s: (
                    s[0].language_overviews if s[0].is_aggregate else (),
                    tuple(sorted(s[1].items())),
                ),
                self._populate_language_cards,
            )
            .on(lambda s: s[0].heatmap, self._update_heatmap)
            .on(lambda s: not s[0].is_aggregate, self._set_single_language_visible)
            .on(lambda s: s[0].highlights, self._update_highlights)
            .on(lambda s: s[0].trend_points, self.trend_chart.set_points)
            .on(lambda s: s[0].depth_bands, self._update_depth)
            .on(
                lambda s: (s[0].diet or s[0].categories, listening_summary_for(s[0])),
                self._update_diet,
            )
            .on(lambda s: s[0].recent_topics, self._update_topics)
        )

    def _card(
        self,
        title: str = "",
        *items: QWidget | QVBoxLayout | QHBoxLayout | None,
        subtitle: str = "",
        key: str = "",
    ) -> controls.Card:
        card = controls.Card(title, subtitle, self)
        card.setProperty("wordsPanel", True)
        card.setMinimumWidth(0)
        if key:
            card.setProperty("exposureCard", key)
        for item in items:
            if item is not None:
                card.add(item)
        return card

    def _build_header(self) -> QHBoxLayout:
        title = form.note(_tr("Exposure"), "exposure.title", "PageTitle", wrap=False)
        self.language_combo = form.named(
            controls.Combo(self), "exposure.language", _tr("Language")
        )
        self.language_combo.currentIndexChanged.connect(self._on_language_changed)
        self.language_combo.hide()

        choices = (
            (ExposureRange.WEEK, _tr("{days}d").format(days=7)),
            (ExposureRange.MONTH, _tr("{days}d").format(days=30)),
            (ExposureRange.ALL, _tr("All")),
        )
        self.range_switch = form.named(
            controls.Segmented(choices, self._span), "exposure.range"
        )
        self.range_switch.changed.connect(self._on_range_selected)
        self.range_buttons: dict[ExposureRange, QPushButton] = {}
        for (span, _), button in zip(choices, self.range_switch.buttons, strict=True):
            button.setObjectName(f"exposure.range.{span.value}")
            self.range_buttons[span] = button
        row = form.row(title, self.language_combo, 1, spacing=12)
        row.addWidget(self.range_switch, 0, Qt.AlignmentFlag.AlignRight)
        self.header_row = row
        return row

    def _build_comprehension_lens(self) -> controls.Card:
        self._familiar_headline = _scaled_label(
            "", "exposure.lens.headline", "StateTitle", 2.0, min_pt=16, wrap=True
        )
        self._delta_label = form.note(
            "", "exposure.lens.delta", "Dim", wrap=False, hidden=True
        )
        top = form.row(spacing=10)
        top.addWidget(self._familiar_headline, 1)
        top.addWidget(self._delta_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.comprehension_bar = _StackedBar(height=10)
        legend = form.row(spacing=12)
        self._known_legend = self._legend_item(legend, "SUCCESS")
        self._known_legend.setToolTip(
            _tr("Words you marked known or covered by your chosen level.")
        )
        self._seen_legend = self._legend_item(legend, "NAV_HOME")
        self._seen_legend.setToolTip(
            _tr("Learning words you have heard several times.")
        )
        self._new_legend = self._legend_item(legend, "SURFACE_3")
        self._new_legend.setToolTip(_tr("Words met only once or twice so far."))
        legend.addStretch(1)

        metrics = form.row(spacing=12)
        self._input_value, input_col, self._milestone_note = self._inline_metric(
            _tr("Input time"), "input"
        )
        self._input_value.setToolTip(
            _tr("Total listening time captured in the selected date range.")
        )
        self.milestone_bar = ExposureBar(fill_token="SUCCESS", height=6)
        self.milestone_bar.setMinimumWidth(36)
        input_col.insertWidget(2, self.milestone_bar)
        self._words_value, words_col, self._words_wpm = self._inline_metric(
            _tr("Words heard"), "words"
        )
        self._words_value.setToolTip(
            _tr("Total word instances heard across your sessions.")
        )
        self._unique_value, unique_col, self._new_today = self._inline_metric(
            _tr("Unique words met"), "unique"
        )
        self._unique_value.setToolTip(
            _tr("Distinct dictionary words encountered while listening.")
        )
        for col in (input_col, words_col, unique_col):
            metrics.addLayout(col, 1)

        return self._card(
            "",
            top,
            self.comprehension_bar,
            legend,
            _Divider(),
            metrics,
            key="exposure.lens",
        )

    def _legend_item(self, row: QHBoxLayout, token: str) -> controls.Measured:
        lbl = controls.label("", "Dim")
        lbl.setMinimumWidth(0)
        row.addLayout(form.row(_SwatchDot(token, self), lbl, spacing=5))
        return lbl

    def _inline_metric(
        self, title: str, key: str
    ) -> tuple[controls.Measured, QVBoxLayout, controls.Measured]:
        cap = form.note(title, "", "Faint")
        cap.setMinimumWidth(0)
        value = _scaled_label(
            "0", f"exposure.hero.{key}.value", "RowTitle", 1.45, min_pt=13
        )
        detail = form.note("", "", "Dim")
        detail.setMinimumWidth(0)
        return value, form.fill(form.column(spacing=2), cap, value, detail), detail

    def _build_heatmap_card(self) -> controls.Card:
        card = self._card(
            _tr("Activity (last {weeks} weeks)").format(weeks=_HEATMAP_COLS),
            key="exposure.activity",
        )
        self.heatmap = ActivityHeatmapWidget(card)
        card.add(self.heatmap)
        self._streak_summary = form.note("", "exposure.activity.summary", "Dim")
        self._streak_summary.setMinimumWidth(0)
        legend = form.row(
            controls.label(_tr("Less"), "Faint"),
            _LegendSwatches(card),
            controls.label(_tr("More"), "Faint"),
            1,
            spacing=6,
        )
        legend.addWidget(self._streak_summary, 1)
        card.add(legend)
        return card

    def _build_trend_legend(self) -> QWidget:
        holder = form.named(QWidget(self), "exposure.trend.legend")
        row = form.row(spacing=14)
        holder.setLayout(row)
        fam_lbl = controls.label(_tr("Familiar words %"), "Faint")
        fam_lbl.setMinimumWidth(0)
        time_lbl = controls.label(_tr("Listening time"), "Faint")
        time_lbl.setMinimumWidth(0)
        row.addLayout(form.row(_LineSwatch("SUCCESS", holder), fam_lbl, spacing=5))
        row.addLayout(form.row(_SwatchDot("NAV_HOME", holder), time_lbl, spacing=5))
        row.addStretch(1)
        return holder

    def _build_trend_chart(self) -> ComprehensionTrendChart:
        self.trend_chart = ComprehensionTrendChart(self)
        return self.trend_chart

    def _on_range_selected(self, value: object) -> None:
        if isinstance(value, ExposureRange) and value is not self._span:
            self._span = value
            self.range_switch.set_value(value)
            self.range_changed.emit(value.value)

    def _on_language_changed(self, index: int) -> None:
        if self._updating_languages or index < 0:
            return
        if isinstance(code := self.language_combo.itemData(index), str) and code:
            self.language_changed.emit(code)

    def set_range(self, span: ExposureRange) -> None:
        if span is not self._span:
            self._span = span
            self.range_switch.set_value(span)

    def set_languages(self, languages: Sequence[tuple[str, str]], active: str) -> None:
        if (key := (tuple(languages), active)) == self._last_languages_key:
            return
        self._last_languages_key = key
        self._updating_languages = True
        try:
            self.language_combo.clear()
            for code, name in languages:
                self.language_combo.addItem(name, code)
            form.choose_data(self.language_combo, active)
            self.language_combo.setVisible(len(languages) >= 2)
        finally:
            self._updating_languages = False

    def _populate_highlight_row(
        self, layout: QVBoxLayout, item: ExposureHighlightItem, *, show_count: bool
    ) -> None:
        row = form.row(spacing=8)
        word_row = _HighlightWordRow(item, self)
        word_row.hovered.connect(self.word_hovered.emit)
        word_row.unhovered.connect(self.word_unhovered.emit)
        word_row.clicked.connect(self.word_clicked.emit)
        row.addWidget(word_row, 1)
        if show_count:
            count = controls.label(
                _tr("heard {count}×").format(count=item.heard), "Dim"
            )
            count.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
            row.addWidget(count, 0)
        if item.suggested_action == "known":
            btn = form.named(
                QPushButton(QApplication.translate("LookupCard", "Mark known"), self),
                f"exposure.known.{item.entry_id}",
                kind="small",
                exposureAction="known",
            )
            btn.setToolTip(_tr("Mark as known"))
            btn.clicked.connect(
                lambda _=False, eid=item.entry_id: self.known_requested.emit(eid)
            )
        elif item.suggested_action == "saved":
            btn = form.named(QPushButton(_tr("Saved"), self), kind="small")
            btn.setEnabled(False)
        else:
            btn = form.named(
                QPushButton(_tr("Save"), self),
                f"exposure.save.{item.entry_id}",
                kind="small",
                exposureAction="save",
            )
            btn.setToolTip(_tr("Save to library"))
            btn.clicked.connect(
                lambda _=False, eid=item.entry_id: self.save_requested.emit(eid)
            )
        if btn.isEnabled():
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row.addWidget(btn, 0)
        layout.addLayout(row)

    def _populate_language_cards(
        self, payload: tuple[Sequence[LanguageOverview], tuple[tuple[str, str], ...]]
    ) -> None:
        overviews, name_items = payload
        language_names = dict(name_items)
        self._last_lang_names = language_names
        _clear_layout(self._languages_row)
        _set_visible(self._languages_box, bool(overviews))
        for overview in overviews:
            name = language_names.get(overview.language, overview.language)
            fam = (
                f"{round(overview.familiar_share * 100)}%"
                if overview.familiar_share is not None
                else "—"
            )
            btn = form.named(
                QPushButton(
                    f"{name}\n{format_duration(overview.input_seconds)} · "
                    f"{overview.unique_words_met:,} · {fam}",
                    self._languages_box,
                ),
                f"exposure.lang_card.{overview.language}",
                kind="quiet",
            )
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumWidth(0)
            btn.clicked.connect(
                lambda _=False, c=overview.language: self.language_selected.emit(c)
            )
            self._languages_row.addWidget(btn, 1)

    def _update_familiarity(self, fam: FamiliaritySummary) -> None:
        if fam.share is None:
            _set_text(
                self._familiar_headline, _tr("Keep listening to unlock familiarity")
            )
            self.comprehension_bar.set_shares(0.0, 0.0)
            _set_text(self._known_legend, _tr("Known"))
            _set_text(self._seen_legend, _tr("Seen {count}+×").format(count=3))
            _set_text(self._new_legend, _tr("New / rare"))
            form.say(self._delta_label, "")
            return
        known_pct = round((fam.known_share or 0.0) * 100)
        seen_pct = round((fam.seen_share or 0.0) * 100)
        _set_text(
            self._familiar_headline,
            _tr("{percent}% familiar speech").format(percent=round(fam.share * 100)),
        )
        self.comprehension_bar.set_shares(fam.known_share or 0.0, fam.seen_share or 0.0)
        _set_text(self._known_legend, f"{_tr('Known')} {known_pct}%")
        _set_text(
            self._seen_legend, f"{_tr('Seen {count}+×').format(count=3)} {seen_pct}%"
        )
        _set_text(
            self._new_legend,
            f"{_tr('New / rare')} {max(0, 100 - known_pct - seen_pct)}%",
        )
        delta_text = ""
        if fam.delta_vs_30d is not None:
            pts = round(fam.delta_vs_30d * 100)
            delta_text = _tr("{delta}% vs {days}d").format(
                delta=f"{'+' if pts >= 0 else ''}{pts}", days=30
            )
        form.say(self._delta_label, delta_text)

    def _update_hero(self, hero: ExposureHero) -> None:
        _set_text(self._input_value, format_duration(hero.input_seconds))
        self.milestone_bar.set_fraction(hero.milestone.fraction)
        note = (
            _tr("All milestones reached")
            if hero.milestone.target_hours is None
            else _tr("{remaining} to {target}h").format(
                remaining=format_duration(hero.milestone.remaining_seconds),
                target=hero.milestone.target_hours,
            )
        )
        _set_text(self._milestone_note, note)
        _set_text(self._words_value, f"{hero.words_heard:,}")
        _set_text(
            self._words_wpm,
            _tr("Keep listening for pace")
            if hero.words_per_minute is None
            else _tr("~{wpm} words / min").format(wpm=hero.words_per_minute),
        )
        _set_text(self._unique_value, f"{hero.unique_words_met:,}")
        _set_text(
            self._new_today,
            _tr("+{count} new today").format(count=f"{hero.new_today:,}"),
        )

    def _update_heatmap(self, heatmap: ActivityHeatmap) -> None:
        self.heatmap.set_heatmap(heatmap)
        best = format_duration(heatmap.best_day_seconds) if heatmap.best_day else "0m"
        _set_text(
            self._streak_summary,
            _tr(
                "Active {active} of {days} days · Longest run {longest} · Best day {best}"
            ).format(
                active=heatmap.active_last_7_days,
                days=7,
                longest=heatmap.longest_streak,
                best=best,
            ),
        )

    def hideEvent(self, event: QHideEvent) -> None:
        self.highlights_cleared.emit()
        super().hideEvent(event)

    def _update_highlights(self, highlights: RisingExposures) -> None:
        self.highlights_cleared.emit()
        for layout, items, show_count, empty_msg in (
            (
                self._graduate_list,
                highlights.ready_to_graduate,
                True,
                _tr("No {first}× or {second}× crossings yet today.").format(
                    first=5, second=GRADUATE_THRESHOLD
                ),
            ),
            (
                self._first_list,
                highlights.first_time,
                False,
                _tr("No recent new words met yet."),
            ),
        ):
            _clear_layout(layout)
            if items:
                for item in items:
                    self._populate_highlight_row(layout, item, show_count=show_count)
            else:
                layout.addWidget(controls.label(empty_msg, "Dim"))

    def _set_empty(self, empty: bool) -> None:
        _set_visible(self._empty_card, empty)
        _set_visible(self._content, not empty)

    def _set_single_language_visible(self, visible: bool) -> None:
        _set_visible(self._radar_box, visible)
        _set_visible(self._depth_card, visible)

    def _update_depth(self, bands: Sequence[DepthBand]) -> None:
        rows: list[tuple[str, float | None, str, str]] = []
        for band in bands:
            if band.total is not None:
                tip = _tr("{known} known · {met} met / {total}").format(
                    known=f"{band.known:,}",
                    met=f"{band.met:,}",
                    total=f"{band.total:,}",
                )
                rows.append(
                    (
                        _depth_label(band.key),
                        band.share,
                        f"{round(band.share * 100)}%",
                        tip,
                    )
                )
            else:
                tip = _tr("{known} known · {met} rarer words met").format(
                    known=f"{band.known:,}",
                    met=f"{band.met:,}",
                )
                stat = _tr("{count} rarer words met").format(count=f"{band.met:,}")
                rows.append((_depth_label(band.key), None, stat, tip))
        self._fill_bar_rows(self._depth_list, self._depth_rows, rows, "NAV_LEARNING")

    def _update_diet(
        self, payload: tuple[Sequence[CategoryShare], ListeningSummary]
    ) -> None:
        diet_rows, summary = payload
        use_summary = should_show_listening_summary(diet_rows)
        if self._diet_card.title is not None:
            _set_text(
                self._diet_card.title,
                _tr("Listening summary") if use_summary else _tr("Immersion diet"),
            )
        if use_summary:
            active_text = (
                _tr("{active} of {total}").format(
                    active=summary.active_days, total=summary.total_days
                )
                if summary.total_days > 0
                else f"{summary.active_days}"
            )
            rows: list[tuple[str, float | None, str, str]] = [
                (_tr("Words heard"), None, f"{summary.words_heard:,}", ""),
                (
                    _tr("Avg per active day"),
                    None,
                    format_duration(summary.avg_daily_seconds),
                    "",
                ),
                (_tr("Active days"), None, active_text, ""),
                (_tr("Best day"), None, format_duration(summary.best_day_seconds), ""),
            ]
            self._diet_is_summary = True
            self._fill_bar_rows(self._diet_list, self._diet_rows, rows, "NAV_HISTORY")
            return
        self._diet_is_summary = False
        self._fill_bar_rows(
            self._diet_list,
            self._diet_rows,
            [
                (
                    _diet_label(s.category),
                    s.share,
                    f"{round(s.share * 100)}% · {format_duration(s.seconds)}",
                    "",
                )
                for s in diet_rows
            ],
            "NAV_HISTORY",
            empty_text=_tr("No listening breakdown yet."),
        )

    def _update_topics(self, topics: Sequence[str]) -> None:
        form.say(
            self._topics_label,
            _tr("Recent topics: {topics}").format(topics=" · ".join(topics))
            if topics
            else "",
        )

    def set_view(
        self,
        view: ExposureView,
        *,
        language_names: Mapping[str, str] | None = None,
    ) -> None:
        self.set_range(view.span)
        self._bound.show((view, dict(language_names) if language_names else {}))

    def _fill_bar_rows(
        self,
        layout: QVBoxLayout,
        cache: list[tuple[controls.Measured, ExposureBar | None, controls.Measured]],
        rows: Sequence[tuple[str, float | None, str, str]],
        fill_token: str,
        *,
        empty_text: str | None = None,
    ) -> None:
        if rows and [bar is not None for _, bar, _ in cache] == [
            share is not None for _, share, _, _ in rows
        ]:
            for (name, bar, stat), (text, share, stat_text, tip) in zip(
                cache, rows, strict=True
            ):
                _set_text(name, text)
                name.setToolTip(tip)
                if bar is not None and share is not None:
                    bar.set_fraction(share)
                    bar.setToolTip(tip)
                _set_text(stat, stat_text)
                stat.setToolTip(tip)
            return
        _clear_layout(layout)
        cache.clear()
        if not rows and empty_text is not None:
            layout.addWidget(controls.label(empty_text, "Dim"))
            return
        for text, share, stat_text, tip in rows:
            name = form.note(text, "", "Dim", wrap=False)
            name.setMinimumWidth(0)
            name.setToolTip(tip)
            stat = form.note(
                stat_text, "", "Faint" if share is not None else "RowTitle", wrap=False
            )
            stat.setMinimumWidth(0)
            stat.setToolTip(tip)
            line = form.row(name, spacing=8)
            row_bar: ExposureBar | None = None
            if share is not None:
                row_bar = ExposureBar(fill_token=fill_token, height=8, parent=self)
                row_bar.setMinimumWidth(36)
                row_bar.set_fraction(share)
                row_bar.setToolTip(tip)
                line.addWidget(row_bar, 1)
            else:
                line.addStretch(1)
            line.addWidget(stat)
            layout.addLayout(line)
            cache.append((name, row_bar, stat))
