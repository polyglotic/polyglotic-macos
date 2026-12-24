"""Bundled language selectors used to display lookups and captions."""

CHINESE_FOR_ROWS = frozenset({"en", "zh", "yue"})
"""Rows eligible for a CC-CEDICT "Chinese for it" reverse lookup: English
and Latin words on Chinese lines, but not words on other-language lines."""

CJK_SCRIPTS = ("zh", "zh-hant", "yue", "ja", "ko")
"""Scripts whose system CJK font families Linux desktops supply."""

UPRIGHT_SCRIPTS = frozenset({"ar", "zh", "zh-hant", "yue", "ja", "ko"})
"""Scripts kept upright because a synthetic slant impairs readability."""
