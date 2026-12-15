"""Exercise the locked Qt platform plugin and font fallback before Linux tests."""

from PySide6.QtGui import QFontDatabase, QFontMetrics
from PySide6.QtWidgets import QApplication


def main() -> None:
    app = QApplication([])
    if app.platformName() != "offscreen":
        raise SystemExit(f"Expected offscreen Qt, got {app.platformName()}")
    families = QFontDatabase.families()
    for family in ("DejaVu Sans", "Noto Sans"):
        if family not in families:
            raise SystemExit(f"Qt cannot find {family}")
    metrics = QFontMetrics(app.font())
    for char in "A中あ":
        if not metrics.inFontUcs4(ord(char)):
            raise SystemExit(f"Qt has no glyph for {char}")


if __name__ == "__main__":
    main()
