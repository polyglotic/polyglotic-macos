"""The retired introduction sample no longer adds its own font surface."""

from polyglotic_desktop.ui_next import learning_page


def test_the_sample_names_chinese_fonts() -> None:
    assert not hasattr(learning_page, "IntroductionSample")
