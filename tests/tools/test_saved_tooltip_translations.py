"""Caption-bar destination tooltip translations (polyglotic-hq 1384, 2891).

1322 carried the old side-panel drafts ("Show saved sentences beside this
caption window") onto the destination button's tooltip. In Preview 17
(647d896df / 2915), the destination button became "Open in Polyglotic"
(with its keycap appended at runtime). Every non-English catalog must carry
a real non-empty translation naming Polyglotic rather than the old
side-panel draft or copied English.
"""

from pathlib import Path

import pytest
from tools.i18n import __main__ as i18n
from tools.i18n import ts

TOOLTIP_KEY = ("CaptionWindow", "Open in Polyglotic", "")

# Side-panel drafts carried over at base commit 5b12bfedc (1322).
OLD_SIDE_PANEL_DRAFTS: dict[str, str] = {
    "cs": "Zobrazit uložené věty vedle tohoto okna titulků",
    "de": "Gespeicherte Sätze neben diesem Untertitelfenster anzeigen",
    "es": "Mostrar frases guardadas junto a esta ventana de subtítulos",
    "fil": "Ipakita ang mga naka-save na pangungusap sa tabi ng window ng caption na ito",
    "fr": "Afficher les phrases enregistrées à côté de cette fenêtre de sous-titres",
    "hi": "सहेजे गए वाक्य इस कैप्शन विंडो के पास दिखाएँ",
    "id": "Tampilkan kalimat tersimpan di samping jendela takarir ini",
    "it": "Mostra le frasi salvate accanto a questa finestra dei sottotitoli",
    "ja": "保存した文をこの字幕ウィンドウの横に表示",
    "ko": "저장한 문장을 이 자막 창 옆에 표시",
    "ms": "Tunjukkan ayat tersimpan di sebelah tetingkap kapsyen ini",
    "nl": "Opgeslagen zinnen naast dit ondertitelvenster tonen",
    "pl": "Pokaż zapisane zdania obok tego okna napisów",
    "pt_BR": "Mostrar frases salvas ao lado desta janela de legendas",
    "ru": "Показывать сохранённые предложения рядом с этим окном субтитров",
    "th": "แสดงประโยคที่บันทึกไว้ข้างหน้าต่างคำบรรยายนี้",
    "tr": "Kaydedilen cümleleri bu altyazı penceresinin yanında göster",
    "uk": "Показувати збережені речення поруч із цим вікном субтитрів",
    "vi": "Hiển thị câu đã lưu bên cạnh cửa sổ phụ đề này",
    "zh_CN": "在此字幕窗口旁显示已保存的句子",
    "zh_TW": "在此字幕視窗旁顯示已儲存的句子",
}

NON_ENGLISH_TS = [
    path
    for path in sorted(i18n.TS_DIR.glob("polyglotic_*.ts"))
    if path.stem != "polyglotic_en"
]


@pytest.mark.parametrize(
    "path",
    NON_ENGLISH_TS,
    ids=[path.stem.removeprefix("polyglotic_") for path in NON_ENGLISH_TS],
)
def test_saved_sentences_tooltip_names_words_page_not_side_panel(path: Path) -> None:
    language = path.stem.removeprefix("polyglotic_")
    catalog = ts.read(path)
    translation = catalog.translations.get(TOOLTIP_KEY)
    assert translation is not None, f"{path.name}: missing {TOOLTIP_KEY[1]!r}"
    draft = translation.forms[0].strip() if translation.forms else ""
    assert draft, f"{path.name}: empty translation for {TOOLTIP_KEY[1]!r}"
    assert draft != TOOLTIP_KEY[1], (
        f"{path.name}: copied English {draft!r} for {TOOLTIP_KEY[1]!r}"
    )
    assert draft != OLD_SIDE_PANEL_DRAFTS.get(language), (
        f"{path.name}: still has 5b12bfedc side-panel draft {draft!r}"
    )
    assert "polyglotic" in draft.casefold(), (
        f"{path.name}: {draft!r} does not name Polyglotic"
    )
