"""Search the existing Settings controls without opening their groups."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from html import escape
from itertools import product
from unicodedata import normalize
from urllib.parse import quote

from PySide6.QtCore import QT_TRANSLATE_NOOP, QEvent, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.listening.hotkeys import DICTATE
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.ui_next import glyphs, style
from polyglotic_desktop.ui_next.controls import Flow, label
from polyglotic_desktop.ui_next.hotkeys_card import (
    HotkeysCard,
    fixed_window_shortcut_rows,
)
from polyglotic_desktop.ui_next.line_actions import LocalKeys, bind_window_keys
from polyglotic_desktop.ui_next.views.contrast import readable_on

SEARCH_ICON_SIZE = 16
"""Logical pixels (14–18), matching the search field's clear icon."""
RESULT_CHEVRON_SIZE = 16
"""Logical pixels (14–18), matching the group rows' chevrons."""
RESULT_ROW_INSET = 8
"""Logical pixels (6–10), inset inside each search result button."""
RESULT_ROW_GAP = 10
"""Logical pixels (8–14), spacing between title/location and value/chevron."""

_MAC_MODIFIER_ALIASES: dict[str, tuple[str, ...]] = {
    "⌃": ("ctrl", "control"),
    "⌥": ("opt", "option", "alt"),
    "⇧": ("shift",),
    "⌘": ("cmd", "command", "ctrl"),
}
_MAC_KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "←": ("left",),
    "→": ("right",),
    "↑": ("up",),
    "↓": ("down",),
    "↩": ("return", "enter"),
}
_STANDARD_MODIFIER_ORDER = ("⌘", "⌥", "⇧", "⌃")


def _expand_mac_shortcut_part(part: str) -> list[str]:
    """Expand one folded shortcut part containing Apple modifier or key symbols."""
    first = next(
        (idx for idx, ch in enumerate(part) if ch in _MAC_MODIFIER_ALIASES),
        -1,
    )
    if first == -1:
        return list(_MAC_KEY_ALIASES.get(part, ()))
    prefix = part[:first].strip()
    idx = first
    mods: list[str] = []
    while idx < len(part) and part[idx] in _MAC_MODIFIER_ALIASES:
        mods.append(part[idx])
        idx += 1
    rest = part[idx:].strip()
    if len(rest) > 1 and rest.startswith("+"):
        rest = rest[1:].strip()
    keys = _MAC_KEY_ALIASES.get(rest, (rest,)) if rest else ("",)
    orders = [tuple(mods)]
    if len(mods) > 1:
        standard = tuple(sorted(mods, key=_STANDARD_MODIFIER_ORDER.index))
        if standard != orders[0]:
            orders.append(standard)
    aliases: list[str] = []
    seen: set[str] = set()
    for order in orders:
        for combo in product(*(_MAC_MODIFIER_ALIASES[m] for m in order)):
            canonical = {"ctrl" if tok == "control" else tok for tok in combo}
            if len(canonical) < len(combo):
                continue
            for key in keys:
                joined = "+".join((*combo, key)) if key else "+".join(combo)
                alias = f"{prefix} {joined}" if prefix else joined
                if alias not in seen:
                    seen.add(alias)
                    aliases.append(alias)
    return aliases


def _shortcut_search_aliases(value: str) -> str:
    """Return searchable ASCII modifier/key aliases for macOS symbol shortcuts."""
    if not any(ch in _MAC_MODIFIER_ALIASES or ch in _MAC_KEY_ALIASES for ch in value):
        return ""
    aliases: list[str] = []
    for raw in value.split(" / "):
        part = raw.strip()
        if part:
            aliases.extend(_expand_mac_shortcut_part(part))
    return " ".join(aliases)


def _tr(text: str) -> str:
    return QApplication.translate("Settings", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("Settings", text, None, n)


SEARCH_WORDS = {
    #: Search words, never shown: other words a learner may type to find
    #: the app's language setting, space-separated. Write your language's
    #: own words: the English ones are searched too.
    "app_language": QT_TRANSLATE_NOOP(
        "Settings", "interface menus language translation"
    ),
    #: Search words, never shown: for Light or dark, space-separated.
    "light_dark": QT_TRANSLATE_NOOP(
        "Settings", "theme appearance dark mode light mode"
    ),
    #: Search words, never shown: for the app's text size, space-separated.
    "text_size": QT_TRANSLATE_NOOP("Settings", "font size bigger smaller zoom"),
    #: Search words, never shown: for Caption contrast, space-separated.
    "caption_contrast": QT_TRANSLATE_NOOP(
        "Settings", "readable background outline shadow"
    ),
    #: Search words, never shown: for Its language (caption language label).
    "language_label": QT_TRANSLATE_NOOP("Settings", "language label tag show language"),
    #: Search words, never shown: for Mandarin Simplified/Traditional script.
    "mandarin_script": QT_TRANSLATE_NOOP(
        "Settings", "mandarin chinese simplified traditional characters script"
    ),
    #: Search words, never shown: for the side panel's side and width.
    "side_panel_position": QT_TRANSLATE_NOOP(
        "Settings", "panel position left right width side"
    ),
    #: Search words, never shown: for Word links, space-separated.
    "word_links": QT_TRANSLATE_NOOP("Settings", "arrows underline lines between words"),
    #: Search words, never shown: for Keyboard shortcuts, space-separated.
    "keyboard_shortcuts": QT_TRANSLATE_NOOP(
        "Settings", "hotkeys keys keyboard dictation"
    ),
    #: Search words, never shown: for Keep sessions, space-separated.
    "keep_sessions": QT_TRANSLATE_NOOP(
        "Settings", "history retention delete transcripts saved"
    ),
    #: Search words, never shown: for Audio clips, space-separated.
    "recording_mode": QT_TRANSLATE_NOOP("Settings", "record recording sound audio"),
    #: Search words, never shown: for Readings (reading lines over
    #: captions), space-separated. Your language's words for them.
    "readings": QT_TRANSLATE_NOOP(
        "Settings",
        "kana romaji furigana pinyin zhuyin bopomofo jyutping "
        "romanization pronunciation respelling",
    ),
    #: Search words, never shown: for starting with the computer.
    "start_at_sign_in": QT_TRANSLATE_NOOP("Settings", "startup login boot"),
    #: Search words, never shown: for the third-party notices.
    "notices": QT_TRANSLATE_NOOP("Settings", "licences licenses open source credits"),
    #: Search words, never shown: for deleting all of History.
    "delete_history": QT_TRANSLATE_NOOP("Settings", "clear erase space disk storage"),
    #: Search words, never shown: for the speakers on Home's Sound card.
    "speakers": QT_TRANSLATE_NOOP("Settings", "output headphones device audio"),
    #: Search words, never shown: for the microphone on Home's Sound card.
    "microphone": QT_TRANSLATE_NOOP("Settings", "input mic device"),
    #: Search words, never shown: for captioning what the learner says.
    "own_speech": QT_TRANSLATE_NOOP("Settings", "my speech mic you"),
    #: Search words, never shown: for deleting learning data on Account.
    "delete_learning": QT_TRANSLATE_NOOP("Settings", "erase privacy data"),
    #: Search words, never shown: for a caption window's text sizes.
    "caption_size": QT_TRANSLATE_NOOP("Settings", "font text bigger smaller"),
    #: Search words, never shown: for a caption window's panel opacity.
    "panel_solid": QT_TRANSLATE_NOOP(
        "Settings", "opacity transparent background see-through"
    ),
    #: Search words, never shown: for a caption window's translation
    #: language, on its language chip.
    "translate_into": QT_TRANSLATE_NOOP("Settings", "translation target language"),
    #: Search words, never shown: for the language a caption window
    #: hears, on its language chip.
    "spoken_language": QT_TRANSLATE_NOOP(
        "Settings", "they speak detect source language heard"
    ),
    #: Search words, never shown: for lines already in the window's
    #: language (its second language), on its language chip.
    "second_language": QT_TRANSLATE_NOOP("Settings", "second language also translate"),
    #: Search words, never shown: for captioning song lyrics in a music
    #: player, on a caption window's language chip.
    "lyrics": QT_TRANSLATE_NOOP("Settings", "lyrics songs singing music"),
    #: Search words, never shown: for the learner's level and
    #: dictionaries, on the Languages page.
    "level": QT_TRANSLATE_NOOP("Settings", "level hsk jlpt dictionary download pack"),
    #: Search words, never shown: for Speaking pace (words per minute).
    "pace": QT_TRANSLATE_NOOP("Settings", "pace wpm words per minute speed rate"),
    #: Search words, never shown: for New words in captions.
    "new_words": QT_TRANSLATE_NOOP(
        "Settings", "new words unfamiliar unknown highlight introductions"
    ),
    #: Search words, never shown: for per-language word-link limits.
    "link_limits": QT_TRANSLATE_NOOP(
        "Settings", "link limit per language common words beyond level"
    ),
    #: Search words, never shown: for the side panel's default tab.
    "side_panel_tab": QT_TRANSLATE_NOOP(
        "Settings", "side panel tab saved words transcript default"
    ),
    #: Search words, never shown: for opening the transcript on caption close.
    "open_transcript_on_close": QT_TRANSLATE_NOOP(
        "Settings", "open transcript close caption window history review after session"
    ),
    #: Search words, never shown: for own speech in Sessions and History.
    "sessions_own_speech": QT_TRANSLATE_NOOP(
        "Settings", "own speech my speech microphone history sessions"
    ),
}
"""Other words a learner may type for each setting Search finds (PARITY
row 61), by its key, marked for translation (`search_words`)."""


def search_words() -> dict[str, str]:
    """`SEARCH_WORDS` in English and in the app's language: a language adds
    its own words and loses none (a learner may type "romaji" in any)."""
    found = {}
    for key, marked in SEARCH_WORDS.items():
        english = str(marked)  # QT_TRANSLATE_NOOP's stub says object
        own = _tr(english)
        found[key] = english if own == english else f"{english} {own}"
    return found


def _search_icon() -> QIcon:
    return glyphs.icon(
        glyphs.Glyph.SEARCH, style.current()["TEXT_DIM"], SEARCH_ICON_SIZE
    )


def highlight_matches(text: str, words: Sequence[str], bg: str, fg: str) -> str:
    """Return `text` as safe HTML with every case-insensitive match of `words`
    marked in `bg`/`fg`, merging overlapping spans cleanly (PARITY row 60)."""
    if not text or not words:
        return escape(text, quote=False)
    folded = normalize("NFKC", text).casefold()
    spans: list[tuple[int, int]] = []
    if len(folded) == len(text):
        for word in words:
            if not word:
                continue
            start = 0
            while (pos := folded.find(word, start)) != -1:
                spans.append((pos, pos + len(word)))
                start = pos + 1
    else:
        lower = text.lower()
        for word in words:
            if not word:
                continue
            start = 0
            while (pos := lower.find(word, start)) != -1:
                spans.append((pos, pos + len(word)))
                start = pos + 1
    if not spans:
        return escape(text, quote=False)
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    parts: list[str] = []
    cursor = 0
    for start, end in merged:
        if start > cursor:
            parts.append(escape(text[cursor:start], quote=False))
        parts.append(
            f'<span style="background-color: {bg}; color: {fg};">'
            f"{escape(text[start:end], quote=False)}</span>"
        )
        cursor = end
    if cursor < len(text):
        parts.append(escape(text[cursor:], quote=False))
    return "".join(parts)


class _SearchResultButton(QPushButton):
    """A search result showing highlighted name, location, current value and
    a chevron, without double-painting QPushButton's native text."""

    def __init__(self, key: str, title: str, location: str) -> None:
        super().__init__()
        self.setObjectName(f"settings.result.{key}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("kind", "ghost")
        self.setProperty("settingsLink", True)
        self.setAccessibleName(title)
        self._title_text = title
        self._location_text = location
        self._plain = f"{title}\n{location}"

        self._title = label("", "RowTitle", wrap=True, copyable=False)
        self._title.setObjectName("settings.result.title")
        self._title.setTextFormat(Qt.TextFormat.RichText)
        self._where = label(location, "Faint", wrap=True, copyable=False)
        self._where.setObjectName("settings.result.where")
        self._where.setTextFormat(Qt.TextFormat.PlainText)
        self._value = label("", "Dim", wrap=False, copyable=False)
        self._value.setObjectName("settings.result.value")
        self._value.setTextFormat(Qt.TextFormat.PlainText)
        self._value.hide()
        self._chevron = QLabel()

        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(2)
        left.addWidget(self._title)
        left.addWidget(self._where)

        row = QHBoxLayout(self)
        row.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        row.setContentsMargins(
            RESULT_ROW_INSET, RESULT_ROW_INSET, RESULT_ROW_INSET, RESULT_ROW_INSET
        )
        row.setSpacing(RESULT_ROW_GAP)
        row.addLayout(left, 1)
        row.addWidget(self._value, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._chevron, 0, Qt.AlignmentFlag.AlignVCenter)
        for part in (self._title, self._where, self._value, self._chevron):
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            part.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._title.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self._where.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )

    def text(self) -> str:
        return self._plain

    def update_result(
        self,
        title_html: str,
        current: str,
        chevron: QPixmap,
    ) -> None:
        self._title.setText(title_html)
        if current:
            self._value.setText(current)
            self._value.show()
            self._plain = f"{self._title_text}\n{self._location_text}\n{current}"
            self.setAccessibleDescription(f"{self._location_text} · {current}")
        else:
            self._value.hide()
            self._plain = f"{self._title_text}\n{self._location_text}"
            self.setAccessibleDescription(self._location_text)
        self._chevron.setPixmap(chevron)


@dataclass
class _SearchEntry:
    key: str
    title: str
    location: str
    searchable: str
    open_setting: Callable[[str], None] | None
    available: QWidget | None
    value: Callable[[], str] | None
    widget: _SearchResultButton | QLabel | None = None


class SettingsFinder(QWidget):
    """A small index of visible, local settings and their current values."""

    searching = Signal(bool)
    focus_wanted = Signal()
    browse_more = Signal()

    def __init__(
        self,
        page: QWidget,
        index: Callable[[], None],
        *,
        local_keys: LocalKeys | None = None,
    ) -> None:
        super().__init__(page)
        self._local_keys = local_keys or LocalKeys()
        self.field = QLineEdit()
        self.field.setObjectName("settings.search")
        self.field.setPlaceholderText(_tr("Search settings"))
        self.field.setAccessibleName(self.field.placeholderText())
        self.field.setClearButtonEnabled(True)
        clear = self.field.findChild(QToolButton)
        if clear is not None:
            clear.setAccessibleName(QApplication.translate("Words", "Clear search"))
            clear.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._magnifier = self.field.addAction(
            _search_icon(), QLineEdit.ActionPosition.LeadingPosition
        )
        self._magnifier.setObjectName("settings.search_icon")
        self._magnifier.setText(self.field.placeholderText())
        self._magnifier.setEnabled(False)
        self.field.installEventFilter(self)
        self.field.textChanged.connect(self.refresh)
        self.field.returnPressed.connect(self._open_first)
        bind_window_keys(
            page, self._local_keys, {WindowAction.FIND: self.focus_wanted.emit}
        )
        self._escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), page)
        self._escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._escape.setEnabled(False)
        self._escape.activated.connect(self._clear_search)

        self.search_box = QWidget()
        search = QHBoxLayout(self.search_box)
        search.setContentsMargins(0, 0, 0, 0)
        search.addWidget(self.field, 1)
        self._hint = label("", "Faint")
        self._hint.setObjectName("settings.search_hint")
        search.addWidget(self._hint)
        self._sync_find_hint()
        self._local_keys.watch(self, self._sync_find_hint)

        self.setObjectName("settings.results")
        self._column = QVBoxLayout(self)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._column.setSpacing(4)
        self._count = label("", "Faint")
        self._count.setObjectName("settings.search_count")
        self._column.addWidget(self._count)
        self._empty = label("", "Dim", wrap=True)
        self._empty.setTextFormat(Qt.TextFormat.PlainText)
        self._empty.setObjectName("settings.search_empty")
        self._column.addWidget(self._empty)
        self._empty_actions = QWidget()
        empty_row = Flow(spacing=8)
        empty_row.setContentsMargins(0, 0, 0, 0)
        self._help = QPushButton(_tr("Search Help for it"))
        self._help.setObjectName("settings.search_help")
        self._help.setCursor(Qt.CursorShape.PointingHandCursor)
        self._help.clicked.connect(self._search_help)
        empty_row.addWidget(self._help)
        self._more = QPushButton(_tr("Browse all settings"))
        self._more.setObjectName("settings.search_more")
        self._more.setCursor(Qt.CursorShape.PointingHandCursor)
        self._more.clicked.connect(self.browse_more)
        empty_row.addWidget(self._more)
        self._empty_actions.setLayout(empty_row)
        self._column.addWidget(self._empty_actions)
        self._entries: list[_SearchEntry] = []
        self._first: _SearchResultButton | None = None
        self._index: Callable[[], None] | None = index
        self._marker_bg = ""
        self._marker_fg = ""
        self._faint = ""
        self._chevron = QPixmap()
        self._refresh_theme_cache()
        QTimer.singleShot(0, self, self.build_index)
        self.hide()

    def _sync_find_hint(self) -> None:
        text = self._local_keys.window_key_label(WindowAction.FIND).replace("+", " ")
        self._hint.setText(text)
        self._hint.setVisible(bool(text))

    def _refresh_theme_cache(self) -> None:
        theme = style.current()
        self._marker_bg = theme["MARKER"]
        self._marker_fg = readable_on(theme["TEXT"], self._marker_bg)
        self._faint = theme["TEXT_FAINT"]
        self._chevron = glyphs.icon(
            glyphs.Glyph.CHEVRON_RIGHT, theme["TEXT_DIM"], RESULT_CHEVRON_SIZE
        ).pixmap(RESULT_CHEVRON_SIZE)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.field and event.type() in (
            QEvent.Type.StyleChange,
            QEvent.Type.PaletteChange,
        ):
            self._magnifier.setIcon(_search_icon())
            self._refresh_theme_cache()
            if self.field.text().strip():
                self.refresh()
        return super().eventFilter(watched, event)

    def build_index(self) -> None:
        if self._index is not None:
            index, self._index = self._index, None
            index()

    def add(
        self,
        key: str,
        title: str,
        group: str,
        open_setting: Callable[[str], None] | None,
        *,
        available: QWidget | None = None,
        value: Callable[[], str] | None = None,
        terms: str = "",
        outside: bool = False,
    ) -> None:
        location = group if outside else " › ".join((_tr("Settings"), group))
        searchable = normalize("NFKC", f"{title} {group} {terms}").casefold()
        self._entries.append(
            _SearchEntry(
                key, title, location, searchable, open_setting, available, value
            )
        )

    def _widget_for(self, entry: _SearchEntry) -> _SearchResultButton | QLabel:
        if entry.widget is not None:
            return entry.widget
        widget: _SearchResultButton | QLabel
        if entry.open_setting is None:
            widget = label("", "Dim", wrap=True, copyable=False)
            widget.setObjectName(f"settings.result.{entry.key}")
            widget.setTextFormat(Qt.TextFormat.RichText)
            widget.setContentsMargins(
                RESULT_ROW_INSET, RESULT_ROW_INSET, RESULT_ROW_INSET, RESULT_ROW_INSET
            )
            widget.setAccessibleName(entry.title)
            widget.setAccessibleDescription(entry.location)
        else:
            widget = _SearchResultButton(entry.key, entry.title, entry.location)
            widget.clicked.connect(partial(entry.open_setting, entry.key))
        widget.hide()
        self._column.addWidget(widget)
        entry.widget = widget
        return widget

    def refresh(self) -> None:
        query = self.field.text().strip()
        words = normalize("NFKC", query).casefold().split()
        if words:
            self.build_index()
        self._first = None
        found = 0
        bg, fg, faint = self._marker_bg, self._marker_fg, self._faint
        chevron = self._chevron
        for entry in self._entries:
            if not words or (
                entry.available is not None and entry.available.isHidden()
            ):
                if entry.widget is not None and not entry.widget.isHidden():
                    entry.widget.hide()
                continue
            current = entry.value() if entry.value is not None else ""
            if current:
                folded_val = normalize("NFKC", current).casefold()
                compact_val = folded_val.replace(" + ", "+")
                aliases = _shortcut_search_aliases(folded_val)
                parts = [entry.searchable, folded_val]
                if compact_val != folded_val:
                    parts.append(compact_val)
                if aliases:
                    parts.append(aliases)
                text = " ".join(parts)
            else:
                text = entry.searchable
            matches = all(word in text for word in words)
            if not matches:
                if entry.widget is not None and not entry.widget.isHidden():
                    entry.widget.hide()
                continue
            found += 1
            widget = self._widget_for(entry)
            marked = highlight_matches(entry.title, words, bg, fg)
            if isinstance(widget, _SearchResultButton):
                widget.update_result(marked, current, chevron)
                if self._first is None:
                    self._first = widget
            else:
                suffix = f" · {escape(current, quote=False)}" if current else ""
                widget.setText(
                    f"<b>{marked}</b><br>"
                    f'<span style="color: {faint};">'
                    f"{escape(entry.location, quote=False)}{suffix}</span>"
                )
            if widget.isHidden():
                widget.show()
        self._count.setText(_trn("%n found", found))
        self._count.setVisible(bool(found))
        self._empty.setText(_tr("No setting matches “{query}”.").format(query=query))
        self._empty.setVisible(not found)
        self._empty_actions.setVisible(not found)
        self._help.setVisible(not found)
        self._more.setVisible(not found)
        self._escape.setEnabled(bool(self.field.text()))
        self.setVisible(bool(words))
        self.searching.emit(bool(words))

    def _clear_search(self) -> None:
        self.field.clear()
        self.field.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _search_help(self) -> None:
        # The Help index has topic links. A browser text fragment finds the
        # query on that page without sending the search text to the server.
        query = quote(self.field.text().strip(), safe="").replace("-", "%2D")
        QDesktopServices.openUrl(QUrl(f"https://polyglotic.io/help/#:~:text={query}"))

    def _open_first(self) -> None:
        if self._first is not None:
            self._first.click()


def index_hotkeys(
    finder: SettingsFinder,
    group: str,
    card: HotkeysCard,
    dictation_value: Callable[[], str],
    open_setting: Callable[[str], None],
    terms: str,
) -> None:
    """Index every hotkey, window key, line key, dictation key, and fixed
    window shortcut so every key shown in Hotkeys is also found in Search."""
    for name, line in card.lines.items():
        finder.add(
            f"hotkey.{name}",
            card.names[name],
            group,
            open_setting,
            value=line.box.text,
            terms=terms,
        )
    for name, row in card.local.items():
        finder.add(
            f"hotkey.{name}",
            card.local_names[name],
            group,
            open_setting,
            value=row.box.text,
            terms=terms,
        )
    finder.add(
        "hotkey.line_keys",
        card.line_switch.switch.text(),
        group,
        open_setting,
        terms=terms,
    )
    finder.add(
        "hotkey.dictate",
        card.names[DICTATE],
        group,
        open_setting,
        value=dictation_value,
        terms=terms,
    )
    for idx, (what, key_text) in enumerate(fixed_window_shortcut_rows()):
        finder.add(
            f"hotkey.fixed.{idx}",
            what,
            group,
            open_setting,
            value=partial(str, key_text),
            terms=terms,
        )


def index_elsewhere(
    finder: SettingsFinder,
    aliases: Mapping[str, str],
    go_elsewhere: Callable[[str, str], None],
) -> None:
    """Settings kept elsewhere, found here and said where (PARITY row 62):
    a page of the main window opens; a caption window's own menu, chip or
    side panel can't, so it's named."""
    tr = QApplication.translate
    home = tr("MainWindow", "Home")
    sound = tr("SoundCard", "Sound")
    menu = _tr("On each caption window's settings menu")
    chip = _tr("On each caption window's language chip")
    for key, title, location, destination, terms in (
        (
            "pace",
            _tr("Speaking pace"),
            home,
            "home",
            "pace",
        ),
        (
            "speakers",
            tr("SoundCard", "Speakers"),
            f"{home} › {sound}",
            "home",
            "speakers",
        ),
        (
            "microphone",
            tr("SoundCard", "Microphone"),
            f"{home} › {sound}",
            "home",
            "microphone",
        ),
        ("own_speech", tr("SoundCard", "What you say"), home, "home", "own_speech"),
        (
            "delete_learning",
            tr("Account", "Delete learning data…"),
            tr("MainWindow", "Account"),
            "account",
            "delete_learning",
        ),
        (
            "level",
            _tr("Your level and dictionaries"),
            tr("MainWindow", "Languages"),
            "learning",
            "level",
        ),
        (
            "caption_size",
            tr("SettingsPopover", "Caption size"),
            menu,
            "",
            "caption_size",
        ),
        (
            "translation_size",
            tr("SettingsPopover", "Translation size"),
            menu,
            "",
            "caption_size",
        ),
        (
            "panel_solid",
            tr("SettingsPopover", "Panel: how solid"),
            menu,
            "",
            "panel_solid",
        ),
        (
            "translate_into",
            tr("SettingsPopover", "Translate into"),
            chip,
            "",
            "translate_into",
        ),
        (
            "spoken_language",
            tr("SettingsPopover", "Spoken language"),
            chip,
            "",
            "spoken_language",
        ),
        (
            "second_language",
            tr("SettingsPopover", "Lines already in this window's language"),
            chip,
            "",
            "second_language",
        ),
        (
            "lyrics",
            tr(
                "SettingsPopover",
                "Caption singing too: the music is sent while it plays",
            ),
            chip,
            "",
            "lyrics",
        ),
        (
            "side_panel_position",
            _tr("The side panel's side and width"),
            _tr("Drag it: each caption window keeps its own"),
            "",
            "side_panel_position",
        ),
    ):
        finder.add(
            key,
            title,
            location,
            partial(go_elsewhere, destination) if destination else None,
            terms=aliases[terms],
            outside=True,
        )
