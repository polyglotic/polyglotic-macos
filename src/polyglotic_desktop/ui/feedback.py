"""The feedback form: report a problem (non-alpha), ask a question, offer to work with us.

MVP.md's "Send feedback", project 053. Suggestions moved to the unified
"Report a problem / Make a suggestion" modal (`ui.problem_report`, project 955).
A short form:
- **what kind** - a problem, a question, or "I'd like to work on Polyglotic";
- **the text** (at most 5,000 characters, protocol.md);
- **how to reply** - an email address or a Discord name: optional, but
  needed to work with us, or we couldn't answer;
- **the app's log**, attached only if ticked (ticked for a problem), and
  then **shown in full before it's sent** - what's shown is what goes;
- Help's "no captions?" check, if the form was opened from there: its
  result (ticks and crosses, no content), shown, and added to the text;
- a line saying what else goes (the app and Windows versions, the
  session ID), and that there's no screenshot: captions on screen can be
  other people's words.

The form only asks: `report()` is what the user chose. `main` adds the
versions and the session ID, keeps the report and sends it. Every string
goes through `tr()`.
"""

from collections.abc import Callable

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QFontDatabase, QPalette, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.report_text import (
    COUNTER_THRESHOLD,
    LOG_TEXT_LIMIT,
    REPLY_TO_LIMIT,
    TEXT_LIMITS,
    clean_report_text,
    limited_clean_text,
)
from polyglotic_desktop.dialog_widgets import (
    MIN_SCROLL,
    WINDOW_FRAME,
    keep_on_screen,
    scrolling_body,
    set_scrolls,
    wrapped_height,
)
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ports.feedback import ReportKind

KINDS: tuple[ReportKind, ...] = ("problem", "question", "work_with_us")


def _tr(text: str) -> str:
    return QApplication.translate("FeedbackDialog", text)


def optional_reply_label() -> str:
    return _tr("How can we reply? (optional)")


def cap_draft(editor: QPlainTextEdit, limit: int) -> tuple[str, bool]:
    """Return the cleaned, limited draft and edit only an over-cap document."""
    raw_text = editor.toPlainText()
    text = limited_clean_text(raw_text, limit)
    cut = len(clean_report_text(raw_text)) > limit
    if cut:
        cursor = editor.textCursor()
        position, anchor = cursor.position(), cursor.anchor()
        editor.setPlainText(text)
        cursor = editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        end = cursor.position()  # Qt positions are UTF-16 units, not Python len().
        cursor.setPosition(min(anchor, end))
        cursor.setPosition(min(position, end), cursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
    return text, cut


class ReplyField(QLineEdit):
    """Contact text for a report, cleaned at the report boundary."""

    def __init__(self) -> None:
        super().__init__()
        self.setPlaceholderText(_tr("Your email or Discord name"))
        reply_palette = self.palette()
        reply_palette.setColor(
            QPalette.ColorRole.PlaceholderText,
            reply_palette.color(QPalette.ColorRole.Text),
        )
        self.setPalette(reply_palette)

    def cap(self) -> tuple[str, bool]:
        """Cap a long paste by cleaned characters, preserving the caret or selection."""
        raw_reply = self.text()
        reply = clean_report_text(raw_reply)
        cut = len(reply) > REPLY_TO_LIMIT
        if cut:
            reply = limited_clean_text(reply, REPLY_TO_LIMIT)
            position = self.cursorPosition()
            selection_start = self.selectionStart()
            selection_length = self.selectionLength()
            self.setText(reply)
            self.end(False)
            end = self.cursorPosition()
            if selection_start >= 0:
                start = min(selection_start, end)
                self.setSelection(start, min(selection_length, end - start))
            else:
                self.setCursorPosition(min(position, end))
        return reply, cut

    def cleaned(self) -> str | None:
        return limited_clean_text(self.text(), REPLY_TO_LIMIT) or None


class FeedbackLog:
    """The plain app log, with a checkbox and exact preview."""

    def __init__(self, layout: QVBoxLayout, raw_log: str | None) -> None:
        self._log = (
            limited_clean_text(raw_log, LOG_TEXT_LIMIT) if raw_log is not None else None
        )
        self.attach = QCheckBox(_tr("Attach the app's log"))
        self.attach.setObjectName("feedback.attach_log")
        layout.addWidget(self.attach)
        self.log_note = QLabel(
            _tr(
                "This is exactly what's sent. The log records what the app did - "
                "never captions, audio or your settings."
            )
            if self._log is not None
            else pc_or_mac(
                _tr("There's no log on this PC yet."),
                _tr("There's no log on this Mac yet."),
            )
        )
        self.log_note.setObjectName("Faint")
        self.log_note.setWordWrap(True)
        layout.addWidget(self.log_note)
        self.log_view = QPlainTextEdit(self._log or "")
        self.log_view.setObjectName("feedback.log")
        self.log_view.setReadOnly(True)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log_view.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        )
        self.log_view.setMinimumHeight(140)
        layout.addWidget(self.log_view)
        self.attach.setEnabled(self._log is not None)
        self.attach.toggled.connect(self.log_view.setVisible)
        self.log_view.hide()

    def set_attached(self, attached: bool) -> None:
        self.attach.setChecked(attached and self._log is not None)

    def attached(self) -> str | None:
        return (self._log or None) if self.attach.isChecked() else None


def can_send(kind: ReportKind, text: str, reply_to: str) -> bool:
    """Something written, within the limit, and a way to reply for someone
    who'd like to work with us (one line)."""
    reply = reply_to.strip()
    return (
        bool(text.strip())
        and len(text) <= TEXT_LIMITS[kind]
        and len(reply) <= REPLY_TO_LIMIT
        and "\n" not in reply
        and (kind != "work_with_us" or bool(reply))
    )


class ReportForm(QDialog):
    """The editable draft and fitted scroll body shared by the two reports."""

    body: QWidget
    scroll_area: QScrollArea
    text: QPlainTextEdit
    count: QLabel
    cut_note: QLabel
    reply: ReplyField

    def __init__(
        self,
        parent: QWidget | None,
        *,
        measure_parts: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._fitting = False
        self._measure_parts = measure_parts

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        QTimer.singleShot(
            0, self, self._fit
        )  # again once styled: its fonts set its height

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        """Fit the middle between the title and Send, allowing it to scroll
        only when the screen's work area is too short, as in Your data.
        The attachments need enough width for their labels and Look buttons.
        """
        screen, outer = self.screen(), self.layout()
        if screen is None or outer is None or self._fitting:
            return
        scroll = self.scroll_area
        area = screen.availableGeometry()
        width = scroll.width()
        if self._measure_parts is not None:
            margins = outer.contentsMargins()
            max_w = area.width() - WINDOW_FRAME
            room_w = max(0, max_w - margins.left() - margins.right())
            min_body = self.body.minimumSizeHint().width()
            bar = scroll.verticalScrollBar().sizeHint().width()
            width = max(width, min(min_body, room_w))
            self._measure_parts(width)
            natural = wrapped_height(self.body, width - bar)
        self._fitting = True
        try:
            scroll.setFixedHeight(0)
            outer.invalidate()
            room = area.height() - WINDOW_FRAME - outer.totalSizeHint().height()
            if self._measure_parts is None:
                natural = wrapped_height(self.body, scroll.width())
            scrolls = natural > room
            if self._measure_parts is None and scrolls:
                # Its words fit beside the scrollbar without flashing under it (269).
                width = scroll.width() - scroll.verticalScrollBar().sizeHint().width()
                natural = max(natural, self.body.heightForWidth(width))
            set_scrolls(scroll, scrolls)
            if self._measure_parts is not None:
                # Give the widest part and the scrollbar room without clipping.
                extra = bar + 4 if scrolls else 0
                needed_width = min(min_body + extra, room_w)
                scroll.setMinimumWidth(needed_width)
                width = max(scroll.width(), needed_width) - (bar if scrolls else 0)
                natural = wrapped_height(self.body, width)
            scroll.setFixedHeight(max(MIN_SCROLL, min(natural, room)))
            outer.invalidate()
            hint = outer.totalSizeHint()
            width = (
                self.width()
                if self._measure_parts is None
                else min(max_w, max(self.width(), hint.width()))
            )
            self.setMinimumHeight(hint.height())
            if self.size() != QSize(width, hint.height()):
                self.resize(width, hint.height())
        finally:
            self._fitting = False
        if self._measure_parts is not None:
            keep_on_screen(self)

    def _check_draft(self, limit: int, cut_words: str, count_words: str) -> str:
        # Cleaning belongs at the payload boundary. Typing can end with a
        # space or newline, and rewriting each edit would lose its selection.
        # Only replace the document when a cleaned draft exceeds the limit.
        text, cut = cap_draft(self.text, limit)
        if cut:
            self.cut_note.setText(cut_words.format(limit=f"{limit:,}"))
        self.count.setText(
            count_words.format(count=f"{len(text):,}", limit=f"{limit:,}")
        )
        self.count.setVisible(len(text) >= limit * COUNTER_THRESHOLD)
        return text

    def _check_reply(self, cut_words: str) -> str:
        reply, cut = self.reply.cap()
        if cut:
            self.cut_note.setText(cut_words.format(limit=f"{REPLY_TO_LIMIT:,}"))
        return reply


class FeedbackDialog(ReportForm):
    def __init__(
        self,
        kind: ReportKind,
        read_log: Callable[[], str | None],
        versions: str,
        with_session: bool,
        parent: QWidget | None = None,
        check_result: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._check_result = (
            limited_clean_text(check_result, LOG_TEXT_LIMIT)
            if check_result is not None
            else None
        )
        self.setObjectName("FeedbackDialog")
        self.setMinimumWidth(560)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 20)
        outer.setSpacing(10)
        self.title = QLabel()
        self.title.setObjectName("PageTitle")
        outer.addWidget(self.title)
        # what's between the title and Send scrolls on a screen too short
        # for it all (`_fit`): at 200 % text size its last note was squeezed
        # 20 px short, cutting its lines (polyglotic-hq 999)
        self.body = QWidget()
        self.body.setObjectName("feedback.body")
        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(outer.spacing())

        self.kind = QComboBox()
        self.kind.setObjectName("feedback.kind")
        for value, name in (
            ("problem", self.tr("A problem")),
            ("question", self.tr("A question")),
            ("work_with_us", self.tr("I'd like to work on Polyglotic")),
        ):
            self.kind.addItem(name, value)
        layout.addWidget(self.kind)

        self.text = QPlainTextEdit()
        self.text.setObjectName("feedback.text")
        self.text.setTabChangesFocus(True)  # Tab goes on, never types a tab (278)
        self.text.setMinimumHeight(120)
        layout.addWidget(self.text)
        self.count = QLabel()
        self.count.setObjectName("Faint")
        self.count.setAlignment(Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self.count)
        self.cut_note = QLabel()
        self.cut_note.setObjectName("Faint")
        layout.addWidget(self.cut_note)

        self.reply_label = QLabel()
        self.reply_label.setObjectName("Dim")
        layout.addWidget(self.reply_label)
        self.reply = ReplyField()
        self.reply.setObjectName("feedback.reply")
        layout.addWidget(self.reply)

        if self._check_result:
            self.check_note = QLabel(
                self.tr(
                    'Help\'s "no captions?" check is added to your report: '
                    "ticks and crosses only. This is exactly what's added:"
                )
            )
            self.check_note.setObjectName("Faint")
            self.check_note.setWordWrap(True)
            layout.addWidget(self.check_note)
            self.check_view = QPlainTextEdit(self._check_result)
            self.check_view.setObjectName("feedback.check")
            self.check_view.setReadOnly(True)
            self.check_view.setMaximumHeight(96)
            layout.addWidget(self.check_view)

        self._app_log = FeedbackLog(layout, read_log())
        self.attach = self._app_log.attach
        self.log_view = self._app_log.log_view

        about = QLabel(
            (
                self.tr("Also sent: {versions}, and the listening session's ID.")
                if with_session
                else self.tr("Also sent: {versions}.")
            ).format(versions=versions)
            + " "
            + self.tr("No screenshot is taken.")
            + " "
            + self.tr(
                "Please don't paste captions of other people's words. We may read "
                "feedback with the help of AI tools (Anthropic's Claude) to sort "
                "and summarise it."
            )
        )
        about.setObjectName("Faint")
        about.setWordWrap(True)
        layout.addWidget(about)
        self.scroll_area = scrolling_body(self.body, "feedback.scroll")
        self.body.setAutoFillBackground(False)
        outer.addWidget(self.scroll_area)

        buttons = QDialogButtonBox()
        self.send = QPushButton(self.tr("Send"))
        self.send.setObjectName("feedback.send")
        self.send.setDefault(True)
        buttons.addButton(self.send, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

        self.kind.currentIndexChanged.connect(self._kind_changed)
        self.text.textChanged.connect(self._check)
        self.reply.textChanged.connect(self._check)
        self.kind.setCurrentIndex(KINDS.index(kind))
        self._kind_changed()

    def chosen_kind(self) -> ReportKind:
        value: ReportKind = self.kind.currentData()
        return value

    def _kind_changed(self) -> None:
        kind = self.chosen_kind()
        self.title.setText(
            {
                "problem": self.tr("Report a problem"),
                "question": self.tr("Ask a question"),
                "work_with_us": self.tr("Help build Polyglotic"),
            }[kind]
        )
        self.setWindowTitle(self.title.text())
        prompt = {
            "problem": self.tr(
                "What happened, roughly when, and what you were captioning "
                "(the kind of app is enough)."
            ),
            "question": self.tr("Ask us anything."),
            "work_with_us": self.tr(
                "A little about you, and what you'd like to work on."
            ),
        }[kind]
        self.text.setPlaceholderText(prompt)
        self.reply_label.setText(
            self.tr("How can we reach you? (needed, so we can reply)")
            if kind == "work_with_us"
            else optional_reply_label()
        )
        # These controls have no persistent visible labels of their own.  Give
        # screen readers the same translated words the learner sees in the
        # dialog rather than exposing their implementation object names.
        self.kind.setAccessibleName(self.title.text())
        self.text.setAccessibleName(prompt)
        self.reply.setAccessibleName(self.reply_label.text())
        self._app_log.set_attached(kind == "problem")
        self._check()

    def _check(self) -> None:
        kind = self.chosen_kind()
        cut_words = self.tr("Cut to {limit} characters")
        text = self._check_draft(
            TEXT_LIMITS[kind], cut_words, self.tr("{count} / {limit}")
        )
        reply = self._check_reply(cut_words)
        self.send.setEnabled(can_send(kind, text, reply))

    def report(self) -> tuple[ReportKind, str, str | None, str | None]:
        """What the user chose: the kind, the text, how to reply (None if
        not given) and the log (None if not attached)."""
        reply = self.reply.cleaned()
        attached = self._app_log.attached()
        text = limited_clean_text(
            self.text.toPlainText(), TEXT_LIMITS[self.chosen_kind()]
        )
        if self._check_result:
            text = f"{text}\n\n--- no-captions check ---\n{self._check_result}"
            text = limited_clean_text(text, TEXT_LIMITS[self.chosen_kind()])
        return self.chosen_kind(), text, reply, attached
