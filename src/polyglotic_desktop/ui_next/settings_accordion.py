"""Collapsible accordion and nested sub-section widgets for Settings."""

from collections.abc import Callable

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next import glyphs, style
from polyglotic_desktop.ui_next.controls import INSET, label

GROUP_ICON_SIZE = tunable(
    "settings.group_icon_size_px",
    18,
    "px",
    (16, 20),
    source="Settings accordion header icon size, keeping icons smaller than row titles",
)
GROUP_NAME_WIDTH = tunable(
    "settings.group_name_width_px",
    168,
    "px",
    (150, 220),
    source=(
        "Settings accordion title column width at base text size, "
        "leaving space for summaries"
    ),
)
GROUP_ROW_GAP = tunable(
    "settings.group_row_gap_px",
    12,
    "px",
    (8, 16),
    source="Horizontal spacing between columns inside a Settings accordion header",
)
GROUP_ROW_INSET = tunable(
    "settings.group_row_inset_px",
    8,
    "px",
    (6, 10),
    source="Horizontal and top-level vertical inset inside a Settings accordion header",
)
NESTED_ICON_SIZE = tunable(
    "settings.nested_icon_size_px",
    16,
    "px",
    (12, 20),
    source="Chevron icon size inside nested Settings collapsible headers",
)
NESTED_ROW_VPAD = tunable(
    "settings.nested_row_vpad_px",
    6,
    "px",
    (2, 12),
    source="Vertical padding inside compact nested Settings collapsible headers",
)
ACCORDION_HEADER_GAP = tunable(
    "settings.accordion_header_gap_px",
    4,
    "px",
    (0, 16),
    source="Vertical spacing between a top-level accordion header and its body",
)
NESTED_HEADER_GAP = tunable(
    "settings.nested_header_gap_px",
    2,
    "px",
    (0, 12),
    source="Vertical spacing between a nested collapsible header and its body",
)
ACCORDION_BODY_TOP = tunable(
    "settings.accordion_body_top_px",
    4,
    "px",
    (0, 16),
    source="Top margin inside an expanded accordion or nested collapsible body",
)
ACCORDION_BODY_BOTTOM = tunable(
    "settings.accordion_body_bottom_px",
    8,
    "px",
    (0, 24),
    source="Bottom margin inside an expanded top-level accordion body",
)
NESTED_BODY_BOTTOM = tunable(
    "settings.nested_body_bottom_px",
    6,
    "px",
    (0, 20),
    source="Bottom margin inside an expanded nested collapsible body",
)
ACCORDION_BODY_GAP = tunable(
    "settings.accordion_body_gap_px",
    12,
    "px",
    (4, 24),
    source="Vertical spacing between cards inside an expanded top-level accordion body",
)
NESTED_BODY_GAP = tunable(
    "settings.nested_body_gap_px",
    8,
    "px",
    (4, 20),
    source="Vertical spacing between controls inside an expanded nested collapsible body",
)


class _Summary(QLabel):
    """A group's summary on one line, cut with "…" where it's too long; the
    whole of it goes to `cut` then, for the button's tooltip - and "" when
    it all shows, as no tooltip repeats what's shown."""

    def __init__(self, cut: Callable[[str], None]) -> None:
        super().__init__()
        self.setObjectName("settings.group.summary")
        self.setProperty("role", "Faint")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.full = ""
        self._cut = cut

    def refresh(self) -> None:
        shown = self.fontMetrics().elidedText(
            self.full, Qt.TextElideMode.ElideRight, self.width()
        )
        self.setText(shown)
        self._cut(self.full if shown != self.full else "")

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.refresh()


class SettingsGroupButton(QPushButton):
    """A single mouse and keyboard target with a shared column layout."""

    def __init__(
        self,
        key: str,
        title: str,
        glyph: glyphs.Glyph | None,
        *,
        prefix: str = "settings.group",
        icon_size: int | None = None,
        summary_name: str = "settings.group.summary",
    ) -> None:
        super().__init__()
        self.setObjectName(f"{prefix}.{key}")
        self.setAccessibleName(title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("kind", "ghost")
        self.setProperty("settingsGroup", True)
        self._glyph = glyph
        self._icon_size = GROUP_ICON_SIZE.value if icon_size is None else icon_size
        self._icon = QLabel() if glyph is not None else None
        self._name = label(title, "RowTitle", wrap=True, copyable=False)
        if glyph is not None:
            self._name.setSizePolicy(
                QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred
            )
            self._name.setFixedWidth(style.px(GROUP_NAME_WIDTH.value))
        self._summary = _Summary(self.setToolTip)
        self._summary.setObjectName(summary_name)
        self._chevron = QLabel()
        row = QHBoxLayout(self)
        row.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        inset = GROUP_ROW_INSET.value
        vpad = inset if glyph is not None else NESTED_ROW_VPAD.value
        row.setContentsMargins(inset, vpad, inset, vpad)
        row.setSpacing(GROUP_ROW_GAP.value)
        parts: list[QWidget] = [self._name, self._summary, self._chevron]
        if self._icon is not None:
            parts.insert(0, self._icon)
        for part in parts:
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(part)
        row.setStretch(parts.index(self._summary), 1)
        self._styled = False
        self._expanded = False

    @property
    def expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        if self._expanded == expanded:
            return
        self._expanded = expanded
        self.setProperty("expanded", expanded)
        if self._styled:
            self._refresh_chevron()

    def set_summary(self, text: str) -> None:
        if self.accessibleDescription() == text:
            return
        self.setAccessibleDescription(text)
        self._summary.full = text
        self._summary.refresh()

    def _refresh_chevron(self) -> None:
        glyph = (
            glyphs.Glyph.CHEVRON_DOWN if self._expanded else glyphs.Glyph.CHEVRON_RIGHT
        )
        ink = style.current()["TEXT_DIM"]
        size = self._icon_size
        self._chevron.setPixmap(glyphs.icon(glyph, ink, size).pixmap(size))

    def _apply_style(self) -> None:
        self._styled = True
        if self._icon is not None and self._glyph is not None:
            self._name.setFixedWidth(style.px(GROUP_NAME_WIDTH.value))
            ink = style.current()["TEXT_DIM"]
            size = self._icon_size
            self._icon.setPixmap(glyphs.icon(self._glyph, ink, size).pixmap(size))
        self._refresh_chevron()
        self._summary.refresh()

    def showEvent(self, event: QShowEvent) -> None:
        if not self._styled:
            self._apply_style()
        super().showEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self._apply_style()


class AccordionSection(QFrame):
    """Collapsible Settings section with a header button and toggleable body."""

    toggled = Signal(bool)

    def __init__(
        self,
        key: str,
        title: str,
        glyph: glyphs.Glyph | None = None,
        *,
        nested: bool = False,
        on_expand: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.key = key
        self._on_expand = on_expand
        self.setObjectName(
            f"settings.sub_box.{key}" if nested else f"settings.accordion.{key}"
        )
        self.header = SettingsGroupButton(
            key,
            title,
            glyph,
            prefix="settings.sub" if nested else "settings.group",
            icon_size=(NESTED_ICON_SIZE.value if nested else GROUP_ICON_SIZE.value),
            summary_name="settings.sub.summary" if nested else "settings.group.summary",
        )
        self.body = QWidget()
        self.body.setObjectName(
            f"settings.sub.{key}.body" if nested else f"settings.section.{key}"
        )
        self.body_layout = QVBoxLayout(self.body)
        if nested:
            self.body_layout.setContentsMargins(
                INSET, ACCORDION_BODY_TOP.value, 0, NESTED_BODY_BOTTOM.value
            )
            self.body_layout.setSpacing(NESTED_BODY_GAP.value)
            self.header.clicked.connect(
                lambda: self.set_expanded(not self.is_expanded(), emit=True)
            )
        else:
            self.body_layout.setContentsMargins(
                0, ACCORDION_BODY_TOP.value, 0, ACCORDION_BODY_BOTTOM.value
            )
            self.body_layout.setSpacing(ACCORDION_BODY_GAP.value)
        self.body.setHidden(True)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(
            NESTED_HEADER_GAP.value if nested else ACCORDION_HEADER_GAP.value
        )
        column.addWidget(self.header)
        column.addWidget(self.body)

    def is_expanded(self) -> bool:
        return not self.body.isHidden()

    def set_expanded(self, expanded: bool, *, emit: bool = False) -> None:
        if expanded and self._on_expand is not None:
            self._on_expand()
        changed = self.is_expanded() != expanded
        if self.body.isHidden() == expanded:
            self.body.setVisible(expanded)
        self.header.set_expanded(expanded)
        if emit and changed:
            self.toggled.emit(expanded)

    def set_summary(self, text: str) -> None:
        self.header.set_summary(text)

    def add_widget(self, widget: QWidget) -> None:
        self.body_layout.addWidget(widget)


class NestedCollapsible(AccordionSection):
    """A compact nested collapsible panel inside an accordion section."""

    def __init__(
        self, key: str, title: str, *, on_expand: Callable[[], None] | None = None
    ) -> None:
        super().__init__(key, title, None, nested=True, on_expand=on_expand)
