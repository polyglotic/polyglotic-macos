"""The distinct window themes exercised by rendering tests."""

from polyglotic_desktop.ui import theme

# Retired settings still load (decision 0306). test_window_theme checks that
# they draw Margin, so each visual check needs just one pass over its colours.
RETIRED_NAMES = ("glaze", "signal")
THEMES = {
    name: look for name, look in theme.THEMES.items() if name not in RETIRED_NAMES
}
LOOKS = [(name, mode) for name in THEMES for mode in ("light", "dark")]
