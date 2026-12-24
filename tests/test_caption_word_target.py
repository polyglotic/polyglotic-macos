"""A caption choice is valid only for the spoken text the learner saw."""

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from queue import SimpleQueue

from tests.learning.fakes import Clock
from tests.lexicon.sample import english_sample
from tests.test_word_actions import (
    APP,
    KNOWN,
    LEAVE,
    NEW,
    OLD,
    RUN,
    update,
)
from tests.ui_next.test_lookup_view import Learner

from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.listening.selection import Place, Selection
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.learning import StoredStatus
from polyglotic_desktop.ui_next.views.caption_word_target import (
    caption_selection,
    caption_word,
)
from polyglotic_desktop.ui_next.views.captions import CaptionLines
from polyglotic_desktop.ui_next.views.word_actions import WordActions


@contextmanager
def owner() -> Iterator[
    tuple[
        EnglishDictionary,
        Vocabulary,
        SimpleQueue[Callable[[], None]],
        BackgroundLearningStore,
    ]
]:
    def opening() -> SqliteLearningStore:
        db = SqliteLearningStore(":memory:")
        for entry in (RUN, LEAVE):
            db.save_status(StoredStatus(entry, "new", "learner", OLD))
        return db

    posts: SimpleQueue[Callable[[], None]] = SimpleQueue()
    dictionary = EnglishDictionary(english_sample())
    with closing(BackgroundLearningStore(opening)) as store:
        words = Vocabulary(
            store, dictionary.facts, "en-frequency", Clock(), status_post=posts.put
        )
        yield dictionary, words, posts, store


def test_caption_selection_rechecks_revision_before_mark() -> None:
    with owner() as (dictionary, words, posts, store):
        tools = Learner(words, dictionary)
        actions = WordActions(tools, prepared=lambda learner: learner is tools)
        view = CaptionLines((APP,), None, keep=3)
        view.set_models(True)
        assert view.apply(update("ran left ran"))
        (line,) = view.lines
        held = Selection(Place(line.key, 0, 12), Place(line.key, 0, 0))
        selection = caption_selection(actions, view, view.lines, held)
        word = caption_word(actions, view, line, 0, 10)
        assert selection and selection.count == 2
        assert word and word.count == 1

        # Same key, same length and even the same entry IDs.
        assert view.apply(update("run left ran"))
        (revised,) = view.lines
        assert revised.key == line.key
        assert not selection.mark(view, held, KNOWN)
        assert not word.mark(view, None, KNOWN)
        assert caption_word(actions, view, line, 0, 10) is None
        assert caption_selection(actions, view, (line,), held) is None
        assert posts.empty() and not store.status_changes()

        selection = caption_selection(actions, view, view.lines, held)
        assert selection and selection.count == 2
        assert not selection.mark(view, None, KNOWN)
        assert view.apply(replace(update("ran"), caption_id=CaptionId("two")))
        assert selection.mark(view, held, KNOWN)
        assert not actions.undo()
        assert words.status_of_entry(RUN).status is NEW
        posts.get(timeout=5)()
        assert words.status_of_entry(RUN).status is KNOWN
        assert words.status_of_entry(LEAVE).status is KNOWN
        assert len(store.status_changes()) == 2
        assert actions.undo()
