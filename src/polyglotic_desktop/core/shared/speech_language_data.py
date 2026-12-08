"""Bundled language data for preparing speech and choosing voices.

Plain Python and available at app startup, independently of downloaded
dictionaries.
"""

FILLERS: dict[str, tuple[str, ...]] = {
    "en": ("uh-huh", "mm-hmm", "um", "uh", "erm", "hmm", "mhm"),
    "zh": ("嗯哼", "嗯", "呃"),
    "yue": ("嗯", "呃"),
}
"""Sounds that fill a pause, by language - from the server's own list
(polyglotic-server ``core/listening/filters.py``, ``FILLER_WORDS``,
2026-11-18), less those that are words too: "mm" (millimetres), 额 (金额,
额外), Vietnamese ừ/ờ ("yes"). The Chinese ones only where they stand
alone, between marks or at an end.
"""

REGIONS: dict[str, tuple[str, ...]] = {
    "zh": ("zh-CN", "zh-SG", "zh-TW"),
    "zh-hant": ("zh-TW", "zh-CN", "zh-SG"),
    "yue": ("zh-HK", "yue-HK"),
    "en": ("en-US", "en-GB", "en-AU", "en-CA", "en-IE", "en-IN"),
    "es": ("es-ES", "es-MX"),
    "pt": ("pt-BR", "pt-PT"),
    "fr": ("fr-FR", "fr-CA", "fr-CH"),
    "de": ("de-DE", "de-AT", "de-CH"),
    "nl": ("nl-NL", "nl-BE"),
    "ja": ("ja-JP",),
    "ko": ("ko-KR",),
    "vi": ("vi-VN",),
    "ru": ("ru-RU",),
    "it": ("it-IT",),
}
"""Each language's voices in learner preference order.

``zh-hant`` is Mandarin written in traditional characters. A language not
listed here takes any voice of its own.
"""
