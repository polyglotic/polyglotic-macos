"""Section layout state and builders for LookupCard."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QLocale, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QTextCharFormat, QTextLayout
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.os_words import on_linux
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.fonts import CJK_FAMILIES, LATIN_FAMILIES
from polyglotic_desktop.ui_next.kit.gender_badges import (
    gender_badge_color,
    gender_badge_colors,
    gender_badge_tooltip,
)
from polyglotic_desktop.ui_next.kit.languages import in_sentence, learned_name
from polyglotic_desktop.ui_next.kit.line_actions import edited_mark
from polyglotic_desktop.ui_next.lookup_parts.copy import (
    _families,
    _font,
    _here_font,
    _meanings,
    _recorded_as,
    _sense_parts,
    _sense_text,
    _status_name,
    _ui,
    answered_by,
    better_voice_steps,
    dictionary_out,
    dismiss_text,
    heard_in,
    here,
    more_readings,
    never_again_text,
    no_voice_steps,
)
from polyglotic_desktop.ui_next.lookup_parts.layout import (
    _DARK_CARD,
    CHENGYU,
    HOVER_WIDTHS,
    PAD,
    SAY_GLYPHS,
    WIDTH,
    _alpha,
    _Box,
    _Painted,
    _Piece,
    _Run,
    fitted,
)
from polyglotic_desktop.ui_next.views.lookup import Card, Lookup, PartsTitle, Shows
from polyglotic_desktop.ui_next.views.speech import Say

if TYPE_CHECKING:
    from polyglotic_desktop.core.lexicon.entries import DictionarySense
    from polyglotic_desktop.core.shared import WordStatus
    from polyglotic_desktop.core.shared.genders import GenderBadge
    from polyglotic_desktop.ports.dictionary import Gender
    from polyglotic_desktop.ui_next.word_speech import WordSpeech


def _tr(text: str) -> str:
    return QApplication.translate("LookupCard", text)


def gender_piece(badge: GenderBadge, *, dark: bool) -> _Piece:
    return _Piece(
        badge.label,
        _ui(12, bold=True),
        gender_badge_color(badge, dark=dark),
        gender_badge_colors(badge, dark=dark),
        tooltip=gender_badge_tooltip(badge),
    )


class CardLayout:
    """Owns theme ink, latest painted layout, hit targets, and section builders."""

    def __init__(
        self,
        model: Lookup,
        status_colors: Mapping[WordStatus, str],
        has_full_dictionary: Callable[[str], bool],
        has_han: Callable[[str], bool],
        is_kanji: Callable[[str | None], bool],
        headline_badges: Callable[[Card], tuple[GenderBadge, ...]],
        reading_badges: Callable[
            [str | None, Sequence[Gender]], tuple[GenderBadge, ...]
        ],
    ) -> None:
        self.model = model
        self._status_colors = status_colors
        self._has_full_dictionary = has_full_dictionary
        self._has_han = has_han
        self._is_kanji = is_kanji
        self._headline_badges = headline_badges
        self._reading_badges = reading_badges
        self.ink = _DARK_CARD
        self.painted = _Painted(style.px(WIDTH))
        self.hits: list[tuple[QRectF, str]] = []

    def set_theme(self, theme: style.Theme) -> bool:
        ink = _DARK_CARD if theme.dark else theme
        if self.ink == ink:
            return False
        self.ink = ink
        return True

    def apply(self, painted: _Painted) -> None:
        self.painted = painted
        self.hits = [(box.rect, box.hit) for box in painted.boxes if box.hit]

    def chip(self, text: str, color: str) -> _Piece:
        return _Piece(
            text,
            _ui(12, bold=True),
            color,
            (_alpha(color, 0.14), _alpha(color, 0.45)),
        )

    def basic_chip(self) -> _Piece:
        return self.chip(_tr("basic dictionary"), self.ink["TEXT_DIM"])

    def headword_font(self, card: Card) -> QFont:
        px = 26 if card.pinned else 20
        if self._is_kanji(card.language):
            return _font(px, (*CJK_FAMILIES["ja"], *LATIN_FAMILIES), bold=False)
        if self._has_han(card.word):
            script = "zh-hant" if card.traditional else "zh"
            return _font(px, (*CJK_FAMILIES[script], *LATIN_FAMILIES), bold=False)
        return _font(px - 2, bold=True)

    def width(self, card: Card) -> int:
        if card.pinned:
            return style.px(WIDTH)
        low, high = (style.px(w) for w in HOVER_WIDTHS)
        if card.shows in (Shows.DICTIONARY_OUT, Shows.NO_DICTIONARY):
            return high
        headline = QFontMetricsF(self.headword_font(card)).horizontalAdvance(card.word)
        sense = (
            _sense_text(card.readings[0].definitions[0])
            if card.readings and card.readings[0].definitions
            else ""
        )
        reading = card.readings[0].reading if card.readings else card.guess
        counterpart = here(card.counterpart)[0] if card.counterpart else ""
        wanted = max(
            headline
            + QFontMetricsF(_font(15)).horizontalAdvance(reading)
            + style.px(110),
            QFontMetricsF(_font(13, _meanings(card))).horizontalAdvance(sense),
            QFontMetricsF(_here_font(card)).horizontalAdvance(counterpart),
        )
        return round(min(high, max(low, wanted + 2 * PAD)))

    def lay_out(
        self,
        card: Card,
        width: int,
        *,
        saying: tuple[str, Say] | None = None,
        speech: WordSpeech | None = None,
        voice_help: bool = False,
        never_again: bool = False,
        copied: bool = False,
        has_collections: bool = False,
        sentence_saved: bool | None = None,
    ) -> _Painted:
        ink = self.ink
        painted = _Painted(width, ink)
        room = (style.px(22) + 4) * (2 if saying else 1)
        if card.pinned:
            self._top(painted, card, saying, room)
        self.headline(painted, card, room)
        if speech is not None and speech.speaking_as is not None:
            painted.text(
                _tr("Saying {word}").format(word=speech.speaking_as),
                _ui(12),
                ink["TEXT_DIM"],
            )
        if (
            saying is not None
            and speech is not None
            and speech.generated_voice(saying[0], card.word, _recorded_as(card))
        ):
            painted.text(_tr("AI voice"), _ui(11), ink["TEXT_DIM"])
        if saying is not None and saying[1] is Say.NO_VOICE and voice_help:
            self._no_voice(painted, saying[0], speech is None or speech.system_voice())
        if (
            saying is not None
            and speech is not None
            and speech.notice == speech.key(card.word, saying[0])
        ):
            self._better_voice(painted, saying[0], never_again)
        if card.shows is Shows.ENTRY and card.pinned:
            self._chips(painted, card)
        if card.counterpart:
            painted.space(3)
            self._counterpart(painted, card)
        if card.answered_by:
            painted.space(3)
            painted.text(answered_by(card.answered_by), _ui(12), ink["TEXT_FAINT"])
        if card.shows is Shows.ENTRY:
            if card.pinned and card.note:
                self._note(painted, card)
            self.readings(painted, card)
            if card.actions:
                self.actions(
                    painted, card, copied=copied, has_collections=has_collections
                )
        elif card.shows is Shows.NOT_FOUND:
            self._not_found(painted, card)
        elif card.shows is Shows.DICTIONARY_OUT:
            self._dictionary_out_row(painted, card)
        elif card.shows is Shows.NO_DICTIONARY:
            painted.space(3)
            name = learned_name(card.language or "")
            msg = (
                _tr(
                    "The {language} dictionary is used once you learn {language}. "
                    "Captions and translation still work."
                )
                if self._has_full_dictionary(card.language or "")
                else _tr(
                    "No dictionary for {language} yet. Captions and translation "
                    "still work."
                )
            )
            painted.text(in_sentence(msg, language=name), _ui(13), ink["TEXT_DIM"])
        elif not card.parts:
            painted.text(
                _tr("No Chinese for it in the dictionary"), _ui(13), ink["TEXT_DIM"]
            )
        if card.parts and (card.pinned or card.shows is Shows.CHINESE_FOR):
            self._parts(painted, card)
        if card.context is not None:
            self._context(painted, card, sentence_saved=sentence_saved)
        if card.offer or card.added:
            self._offer(painted, card)
        return painted

    def _offer(self, painted: _Painted, card: Card) -> None:
        ink = self.ink
        painted.space(10)
        if not card.offer:
            name = learned_name(card.added)
            mb = QLocale().toString(card.added_pack / 1_000_000, "f", 1)
            msg = (
                _tr(
                    "{language} is on your Learning page now, with its dictionary "
                    "to download there ({size} MB)."
                )
                if card.added_pack
                else _tr("{language} is on your Learning page now.")
            )
            painted.text(
                in_sentence(msg, language=name, size=mb), _ui(12), ink["TEXT_DIM"]
            )
            return
        name = learned_name(card.offer)
        painted.text(
            in_sentence(_tr("Learning {language}?"), language=name),
            _ui(12),
            ink["TEXT_DIM"],
        )
        painted.space(2)
        accent, border = ink["ACCENT"], QColor(ink["BORDER"])
        learn = in_sentence(_tr("Learn {language} too"), language=name)
        painted.row(
            [
                _Piece(
                    learn,
                    _ui(12, bold=True),
                    accent,
                    (None, _alpha(accent, 0.8)),
                    "learn_too",
                ),
                _Piece(
                    _tr("Not now"), _ui(12), ink["TEXT_DIM"], (None, border), "not_now"
                ),
            ],
            gap=6,
        )

    def _top(
        self,
        painted: _Painted,
        card: Card,
        saying: tuple[str, Say] | None,
        room: int,
    ) -> None:
        ink = self.ink
        size = style.px(22)
        close = QRectF(painted.width - PAD - size, 8, size, size)
        painted.boxes.append(_Box(close, radius=6, hit="close"))
        glyph = QPointF(close.left() + style.px(6), close.top() + style.px(16))
        painted.runs.append(_Run("✕", _font(13), QColor(ink["TEXT_DIM"]), glyph))
        if saying is not None:
            say = QRectF(close.left() - size - 4, 8, size, size)
            painted.boxes.append(_Box(say, radius=6, hit="say"))
            shape, color = SAY_GLYPHS[saying[1]]
            inset = size * 0.18
            painted.glyphs.append(
                (shape, say.adjusted(inset, inset, -inset, -inset), QColor(ink[color]))
            )
        if card.back_to:
            back = _Piece(
                f"←  {card.back_to}",
                _font(13, _meanings(card)),
                ink["TEXT"],
                (None, None),
                "back",
            )
            hint = _Piece(_tr("Backspace"), _ui(12), ink["TEXT_FAINT"])
            painted.row([back, hint], gap=2, right=room)

    def _no_voice(self, painted: _Painted, language: str, system: bool) -> None:
        ink = self.ink
        painted.space(4)
        painted.text(no_voice_steps(language, system), _ui(12), ink["TEXT_DIM"])
        if on_linux():
            return
        painted.space(2)
        painted.row(
            [
                _Piece(
                    _tr("Open speech settings"),
                    _ui(12, bold=True),
                    ink["ACCENT"],
                    (None, _alpha(ink["ACCENT"], 0.8)),
                    "add_voice",
                )
            ]
        )

    def _better_voice(
        self, painted: _Painted, language: str, never_again: bool
    ) -> None:
        ink = self.ink
        painted.space(4)
        painted.text(better_voice_steps(language), _ui(12), ink["TEXT_DIM"])
        painted.space(2)
        tick = "☑" if never_again else "☐"
        dim, accent = _alpha(ink["TEXT_DIM"], 0.6), _alpha(ink["ACCENT"], 0.8)
        label = f"{tick} {never_again_text(language)}"
        painted.row(
            [
                _Piece(label, _ui(12), ink["TEXT"], (None, dim), "voice_never"),
                _Piece(
                    dismiss_text(),
                    _ui(12, bold=True),
                    ink["ACCENT"],
                    (None, accent),
                    "voice_dismiss",
                ),
            ]
        )

    def headline(self, painted: _Painted, card: Card, room: int = 26) -> None:
        ink = self.ink
        right = room if card.pinned else 0
        font = self.headword_font(card)
        smaller, fits = fitted(card.word, font, painted.right - right - PAD)
        pieces = [_Piece(card.word, smaller if fits else font, ink["TEXT"])]
        reading = card.readings[0].reading if card.readings else card.guess
        if reading and (self.model.is_chinese or not card.pinned):
            pieces.append(_Piece(reading, _font(15, _families(card)), ink["ACCENT"]))
        if card.other:
            families = (*CJK_FAMILIES["zh"], *LATIN_FAMILIES)
            pieces.append(_Piece(card.other, _font(15, families), ink["TEXT_FAINT"]))
        if card.base:
            faint = ink["TEXT_FAINT"]
            pieces.append(_Piece(f"→ {card.base}", _font(14, _families(card)), faint))
        for badge in self._headline_badges(card):
            pieces.append(gender_piece(badge, dark=ink.dark))
        if not card.pinned and card.status is not None:
            color = ink[self._status_colors[card.status]]
            pieces.append(self.chip(_status_name(card.status), color))
        if not card.pinned and card.basic:
            pieces.append(self.basic_chip())
        painted.row(pieces, gap=10, right=right)

    def _chips(self, painted: _Painted, card: Card) -> None:
        ink = self.ink
        pieces = []
        if card.status is not None:
            color = ink[self._status_colors[card.status]]
            pieces.append(self.chip(_status_name(card.status), color))
        if card.saved and not card.actions:
            pieces.append(self.chip(_tr("Learning"), ink["SUCCESS"]))
        if card.chengyu:
            pieces.append(
                self.chip(_tr("chengyu"), CHENGYU if ink.dark else ink["WARNING"])
            )
        if card.basic:
            pieces.append(self.basic_chip())
        if card.heard:
            pieces.append(_Piece(heard_in(card.heard), _ui(12), ink["TEXT_FAINT"]))
        if pieces:
            painted.space(2)
            painted.row(pieces, gap=6)

    def _counterpart(self, painted: _Painted, card: Card) -> None:
        ink = self.ink
        text, (start, end) = here(card.counterpart)
        faint = QTextCharFormat()
        faint.setForeground(QColor(ink["TEXT_FAINT"]))
        formats = [(a, b, faint) for a, b in ((0, start), (end, len(text))) if a < b]
        painted.space(4 if card.shows is Shows.NO_DICTIONARY else 3)
        painted.text(text, _here_font(card), ink["TEXT"], formats=formats)

    def _note(self, painted: _Painted, card: Card) -> None:
        ink = self.ink
        prefix = f"{card.note}  "
        text = f"{prefix}{edited_mark()}"
        faint = QTextCharFormat()
        faint.setForeground(QColor(ink["TEXT_FAINT"]))
        start = len(prefix.encode("utf-16-le")) // 2
        end = len(text.encode("utf-16-le")) // 2
        painted.space(3)
        painted.text(text, _ui(13), ink["TEXT"], formats=[(start, end, faint)])

    def readings(self, painted: _Painted, card: Card) -> None:
        ink = self.ink
        meanings = _font(13, _meanings(card))
        split_genders = (
            any(r.genders for r in card.readings)
            and len({r.genders for r in card.readings}) > 1
        )
        for index, reading in enumerate(card.readings):
            painted.space(3)
            if not card.pinned:
                self.definitions(painted, reading.definitions[:1], meanings, False)
                continue
            badges = (
                self._reading_badges(card.language, reading.genders)
                if split_genders and reading.genders
                else ()
            )
            shown_reading = (
                reading.reading if (index or not self.model.is_chinese) else ""
            )
            if badges:
                row_pieces = [gender_piece(badge, dark=ink.dark) for badge in badges]
                if shown_reading:
                    row_pieces.append(
                        _Piece(shown_reading, _font(14, _families(card)), ink["ACCENT"])
                    )
                painted.row(row_pieces, gap=6)
            elif shown_reading:
                painted.text(shown_reading, _font(14, _families(card)), ink["ACCENT"])
            self.definitions(painted, reading.definitions, meanings, True)
            if reading.measure_words:
                mw = ", ".join(reading.measure_words)
                msg = _tr("Measure word: {words}").format(words=mw)
                painted.text(msg, _ui(12), ink["TEXT_FAINT"])
        if card.more_readings:
            painted.text(more_readings(card.more_readings), _ui(12), ink["TEXT_FAINT"])

    @staticmethod
    def definitions(
        painted: _Painted,
        senses: Sequence[DictionarySense],
        font: QFont,
        numbered: bool,
    ) -> None:
        text = ""
        labels = []
        machine_labels: list[tuple[int, int, QTextCharFormat]] = []
        for index, sense in enumerate(senses, 1):
            if numbered:
                text += ("   " if index > 1 else "") + f"{index}. "
            before, classes, after = _sense_parts(sense)
            text += before
            if classes:
                label = QTextLayout.FormatRange()
                label.start = len(text.encode("utf-16-le")) // 2
                label.length = len(classes.encode("utf-16-le")) // 2
                label.format.setFont(_ui(13))
                labels.append(label)
            text += classes + after
            marker = " · Machine-made"
            if sense.gloss.endswith(marker):
                start = len(text) - len(marker) + 1
                quiet = QTextCharFormat()
                quiet.setForeground(QColor(painted.ink["TEXT_FAINT"]))
                quiet.setFont(_ui(12))
                machine_labels.append((start, len(text), quiet))
        painted.text(
            text or "-", font, painted.ink["TEXT"], formats=machine_labels, fonts=labels
        )

    def _not_found(self, painted: _Painted, card: Card) -> None:
        painted.space(3)
        if not self.model.is_chinese and not card.meaning:
            painted.text(_tr("Not in the dictionary"), _ui(13), self.ink["TEXT_DIM"])
            return
        text = (
            _tr("Full phrase not found - {meaning}").format(meaning=card.meaning)
            if card.meaning
            else _tr("Full phrase not found")
        )
        painted.text(text, _ui(13), self.ink["TEXT_DIM"])

    def _dictionary_out_row(self, painted: _Painted, card: Card) -> None:
        assert card.problem is not None
        what, fix = dictionary_out(card.problem, self.model.is_chinese)
        painted.space(3)
        painted.text(what, _ui(13, bold=True), self.ink["TEXT"])
        painted.text(fix, _ui(12), self.ink["TEXT_DIM"])

    def actions(
        self,
        painted: _Painted,
        card: Card,
        *,
        copied: bool = False,
        has_collections: bool = False,
    ) -> None:
        ink = self.ink
        painted.space(8)
        ok, border, fg = ink["SUCCESS"], QColor(ink["BORDER"]), ink["TEXT"]
        accent = QColor(ink["ACCENT"])
        save_fg, save_bg, save_label, save_hit = (
            (ok, (_alpha(ok, 0.18), _alpha(ok, 0.8)), f"✓ {_tr('Learning')}", "remove")
            if card.saved
            else (ink["ACCENT_TEXT"], (accent, accent), _tr("Mark learning"), "save")
        )
        pieces = [_Piece(save_label, _ui(12, bold=True), save_fg, save_bg, save_hit)]
        if has_collections:
            pieces.append(
                _Piece("▾", _ui(12, bold=True), save_fg, save_bg, "collections")
            )
        if card.status is not None:
            k_lbl = f"✓ {_tr('Known')}" if card.known else _tr("Known")
            k_bg = _alpha(ink["TEXT_DIM"], 0.2) if card.known else None
            pieces.append(_Piece(k_lbl, _ui(12), fg, (k_bg, border), "known"))
        c_lbl = f"✓ {_tr('Copied')}" if copied else _tr("Copy")
        pieces.append(_Piece(c_lbl, _ui(12), fg, (None, border), "copy"))
        painted.row(pieces, gap=6)

    def _parts(self, painted: _Painted, card: Card) -> None:
        ink = self.ink
        title = {
            PartsTitle.INSIDE: _tr("Parts of this word"),
            PartsTitle.WORDS_AND_CHARACTERS: _tr("Words and characters"),
            PartsTitle.CHINESE_FOR: _tr("Chinese equivalent"),
        }[card.parts_title or PartsTitle.INSIDE]
        painted.space(8)
        painted.row([_Piece(title.upper(), _ui(12, bold=True), ink["TEXT_FAINT"])])
        hanzi = (
            _font(17, _families(card))
            if card.basic
            else _font(17, (*CJK_FAMILIES["zh"], *LATIN_FAMILIES))
        )
        small = _font(13)
        meanings = _font(13, _meanings(card))
        for index, part in enumerate(card.parts):
            top_y = painted.y
            words = QFontMetricsF(hanzi)
            baseline = top_y + 4 + words.ascent()
            x = PAD + 8.0
            number = painted.new_line()
            painted.runs.append(
                _Run(part.word, hanzi, QColor(ink["TEXT"]), QPointF(x, baseline))
            )
            painted.selectable(part.word, hanzi, x, baseline, number)
            x += words.horizontalAdvance(part.word) + 10
            meaning = part.meaning or _tr("not in the dictionary")
            meaning_font = meanings if part.meaning else _ui(13)
            rest = QFontMetricsF(small)
            if part.reading:
                accent = QColor(ink["ACCENT"])
                painted.runs.append(
                    _Run(part.reading, small, accent, QPointF(x, baseline))
                )
                painted.selectable(part.reading, small, x, baseline, number)
                x += rest.horizontalAdvance(part.reading) + 8
            room = painted.right - 8 - x
            shown = QFontMetricsF(meaning_font).elidedText(
                meaning, Qt.TextElideMode.ElideRight, room
            )
            dim = QColor(ink["TEXT_DIM"])
            painted.runs.append(_Run(shown, meaning_font, dim, QPointF(x, baseline)))
            painted.selectable(shown, meaning_font, x, baseline, number)
            height = words.height() + 8
            rect = QRectF(PAD, top_y, painted.right - PAD, height)
            if card.pinned:
                painted.boxes.append(_Box(rect, radius=8, hit=f"part:{index}"))
            painted.y = top_y + height + 1

    def _context(
        self, painted: _Painted, card: Card, *, sentence_saved: bool | None
    ) -> None:
        ink = self.ink
        ctx = card.context
        assert ctx is not None
        painted.space(10)
        top_y = painted.y
        formats = []
        if card.found_at is not None:
            bold = QTextCharFormat()
            bold.setFontWeight(QFont.Weight.Bold)
            bold.setForeground(QColor(ink["ACCENT"]))
            formats.append((*card.found_at, bold))
        families = (*CJK_FAMILIES["zh"], *LATIN_FAMILIES)
        painted.text(ctx.sentence, _font(13, families), ink["TEXT"], PAD + 10, formats)
        if ctx.translation:
            dim = ink["TEXT_DIM"]
            painted.text(ctx.translation, _font(12, families), dim, PAD + 10)
        bar = QRectF(PAD, top_y, 2, painted.y - top_y - 2)
        painted.boxes.append(_Box(bar, QColor(ink["BORDER"]), radius=1))
        if card.pinned and sentence_saved is not None:
            painted.space(6)
            ok, dim, border = ink["SUCCESS"], ink["TEXT"], QColor(ink["BORDER"])
            piece = (
                _Piece(
                    f"✓ {_tr('Sentence saved')}",
                    _ui(12, bold=True),
                    ok,
                    (_alpha(ok, 0.18), _alpha(ok, 0.8)),
                    "save_sentence",
                )
                if sentence_saved
                else _Piece(
                    _tr("Save sentence"), _ui(12), dim, (None, border), "save_sentence"
                )
            )
            painted.row([piece])
