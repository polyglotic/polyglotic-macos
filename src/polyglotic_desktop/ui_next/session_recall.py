"""On-demand gap recall in the kept transcript."""

from collections.abc import Callable, Iterator

from PySide6.QtCore import QCoreApplication, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.app.session_recall import RECALL_CHOICES, RecallQuestion
from polyglotic_desktop.ui_next.controls import Flow, label


def _tr(text: str) -> str:
    return QCoreApplication.translate("SessionRecall", text)


class SessionRecall(QWidget):
    line_wanted = Signal(int)

    def __init__(
        self,
        load: Callable[[], Iterator[tuple[RecallQuestion, ...] | None]],
        *,
        heading: str = "",
        on_open_study: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__()
        self._load = load
        self._on_open_study = on_open_study
        self._pending: Iterator[tuple[RecallQuestion, ...] | None] | None = None
        self._questions: tuple[RecallQuestion, ...] | None = None
        self._index = 0
        self._answer: str | None = None
        self._step = QTimer(self, singleShot=True)
        self._step.timeout.connect(self._read_page)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self.heading_label: QLabel | None = None
        if heading:
            self.heading_label = QLabel(heading, self)
            self.heading_label.setObjectName("session_page.saved_heading")
            self.heading_label.setProperty("role", "Dim")
            header.addWidget(self.heading_label)
        header.addStretch(1)

        self.toggle = QPushButton(_tr("Review these"), self)
        self.toggle.setObjectName("history.recall")
        self.toggle.setCheckable(True)
        self.toggle.setProperty("kind", "quiet")
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle.toggled.connect(self._toggle)
        header.addWidget(self.toggle)
        root.addLayout(header)

        self.body = QWidget(self)
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 4, 0, 4)
        body.setSpacing(6)
        self.progress = label("", "Dim", wrap=True)
        self.cue = self._reading_label()
        self.translation = self._reading_label()
        for element in (self.progress, self.cue, self.translation):
            body.addWidget(element)

        choices = Flow(spacing=8, line_spacing=6)
        self.answers = tuple(QPushButton() for _ in range(RECALL_CHOICES))
        for index, button in enumerate(self.answers):
            button.clicked.connect(lambda _checked=False, at=index: self._choose(at))
            choices.addWidget(button)
        body.addLayout(choices)

        review = Flow(spacing=8, line_spacing=6)
        self.result = self._reading_label()
        review.add_widget(self.result, 1)
        self.source = QPushButton(_tr("Show in transcript"))
        self.source.clicked.connect(self._show_source)
        review.addWidget(self.source)
        self.advance = QPushButton()
        self.advance.clicked.connect(self._advance)
        review.addWidget(self.advance)
        body.addLayout(review)
        root.addWidget(self.body)
        self.body.hide()

    @staticmethod
    def _reading_label() -> QLabel:
        item = QLabel()
        item.setTextFormat(Qt.TextFormat.PlainText)
        item.setWordWrap(True)
        item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        return item

    def _toggle(self, shown: bool) -> None:
        if shown and self._on_open_study is not None and self._on_open_study():
            self.toggle.setChecked(False)
            return
        self.body.setVisible(shown)
        if shown:
            if self._questions is None:
                if self._pending is None:
                    self._pending = self._load()
                self._step.start(0)
            self._render()
        else:
            self._step.stop()

    def _read_page(self) -> None:
        assert self._pending is not None
        self._questions = next(self._pending, ())
        if self._questions is None:
            self._step.start(0)
        else:
            self._pending = None
            self._render()

    def _current(self) -> RecallQuestion | None:
        questions = self._questions or ()
        return questions[self._index] if self._index < len(questions) else None

    def _choose(self, index: int) -> None:
        question = self._current()
        if question is not None and self._answer is None:
            self._answer = question.choices[index]
            self._render()

    def _show_source(self) -> None:
        question = self._current()
        if question is not None:
            self.line_wanted.emit(question.line_number)

    def _advance(self) -> None:
        self._index = self._index + 1 if self._current() is not None else 0
        self._answer = None
        self._render()

    def _render(self) -> None:
        question = self._current()
        answered = self._answer is not None
        total = len(self._questions or ())
        if question is not None:
            self.progress.setText(
                _tr("Question {at} of {total}").format(at=self._index + 1, total=total)
            )
        elif self._questions is None:
            self.progress.setText(_tr("Finding lines for recall…"))
        elif total:
            self.progress.setText(_tr("Recall complete"))
        else:
            self.progress.setText(
                _tr("There aren’t enough words in this session for recall.")
            )

        self.cue.setVisible(question is not None)
        self.translation.setVisible(question is not None)
        self.source.setVisible(question is not None and answered)
        self.result.setVisible(question is not None and answered)
        self.advance.setVisible(bool(total))
        if question is None:
            self.advance.setText(_tr("Again"))
        else:
            self.advance.setText(_tr("Next") if answered else _tr("Skip"))
        for button in self.answers:
            button.setVisible(question is not None)
            button.setEnabled(not answered)
        if question is not None:
            self.cue.setText(question.cue)
            self.translation.setText(question.translation)
            for button, word in zip(self.answers, question.choices, strict=True):
                button.setText(word.replace("&", "&&"))
            if answered:
                self.result.setText(
                    _tr("Right.")
                    if self._answer == question.missing_word
                    else _tr("It was {word}.").format(word=question.missing_word)
                )
