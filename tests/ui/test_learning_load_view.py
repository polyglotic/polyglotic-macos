"""The retired Learning Load mode stays inert in old settings files."""

from tests.ui.fakes import MemorySettingsStore

from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.caption_window import look_ink
from polyglotic_desktop.ui_next.render.caption_layout import Ink

LINE = "这个人研究电脑游戏足球"
SPANS = {"这个": (0, 2), "人": (2, 3), "研究": (3, 5), "电脑": (5, 7)}
SPANS |= {"游戏": (7, 9), "足球": (9, 11)}


def test_the_labs_mode_went_and_an_old_files_keys_stay() -> None:
    """Old raw keys remain on disk but cannot restore retired word colours."""
    old = {"load": True, "load_colours": "orange_blue", "load_rare": "dimmed"}
    store = MemorySettingsStore({"caption_lab": old})
    settings = Settings(store)
    assert not hasattr(settings.value, "caption_lab")
    settings.update(text_scale=1.2)
    assert store.values["caption_lab"] == old

    look = __import__(
        "polyglotic_desktop.main", fromlist=["caption_look"]
    ).caption_look(AppSettings.from_stored({"caption_lab": old}))
    ink = look_ink(Ink(), look)
    assert ink.said_in_link_colours and ink.translation_in_link_colours
