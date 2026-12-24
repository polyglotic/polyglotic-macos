"""Dialogs, delete rollback, undo toast, and retention flows for HistoryPage."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import Future
from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QMessageBox, QWidget

from polyglotic_desktop.core.collections import CollectionKind
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ports.history import HistoryDeleteError, HistoryRestoreError
from polyglotic_desktop.ui_next.kit.toast import current_toast, show_toast
from polyglotic_desktop.ui_next.views.history_tiles import (
    collected_names_for,
    plan_session_deletion,
)
from polyglotic_desktop.ui_next.views.list_selection import UNDO_TOAST_SEC

if TYPE_CHECKING:
    from polyglotic_desktop.core.collections import CollectionStore
    from polyglotic_desktop.core.learning.sentences import SavedSentence
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.ports.history import (
        DeletedSession,
        SessionHeader,
        SessionIndex,
    )
    from polyglotic_desktop.ui_next.history_page import HistoryPage


def _tr(text: str) -> str:
    return QApplication.translate("HistoryPage", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("HistoryPage", text, None, n)


def keep_for_choices() -> tuple[tuple[KeepFor, str, str], ...]:
    return (
        (
            KeepFor.FOREVER,
            _tr("Until you delete them"),
            _tr(
                "Nothing expires: every session, with its audio, stays in History until you delete it."
            ),
        ),
        (
            KeepFor.ASK,
            _tr("Ask before quitting"),
            _tr(
                "Sessions and their audio are kept while Polyglotic runs. When you quit, you choose whether History keeps them."
            ),
        ),
        (
            KeepFor.NEVER,
            _tr("Don't keep"),
            _tr(
                "New sessions and their audio aren't kept unless you press Keep on one. You're asked about the ones already kept."
            ),
        ),
    )


def keep_policy_label(keep_for: KeepFor, *, pending: bool) -> str:
    if pending:
        return pc_or_mac(_tr("On this PC only"), _tr("On this Mac only"))
    policy = (
        _tr("Kept until you delete them")
        if keep_for is KeepFor.FOREVER
        else _tr("Ask before quitting")
        if keep_for is KeepFor.ASK
        else _tr("Not kept")
        if keep_for is KeepFor.NEVER
        else _trn("Kept for %n days", keep_for.value)
    )
    return pc_or_mac(
        _tr("On this PC only · {policy}"), _tr("On this Mac only · {policy}")
    ).format(policy=policy)


def _confirm_choice(
    parent: QWidget,
    *,
    object_name: str,
    icon: QMessageBox.Icon,
    title: str,
    text: str,
    cancel_label: str,
    confirm_label: str,
    cancel_role: QMessageBox.ButtonRole = QMessageBox.ButtonRole.RejectRole,
) -> bool:
    choice = QMessageBox(icon, title, text, parent=parent)
    choice.setObjectName(object_name)
    cancel = choice.addButton(cancel_label, cancel_role)
    confirm = choice.addButton(confirm_label, QMessageBox.ButtonRole.DestructiveRole)
    choice.setDefaultButton(cancel)
    choice.setEscapeButton(cancel)
    choice.exec()
    return choice.clickedButton() is confirm


def confirm_discard_on_quit(parent: QWidget) -> bool:
    return _confirm_choice(
        parent,
        object_name="history.ask_before_quit",
        icon=QMessageBox.Icon.Question,
        title=_tr("Keep these sessions in History?"),
        text="",
        cancel_label=_tr("Keep them"),
        confirm_label=_tr("Don't keep"),
        cancel_role=QMessageBox.ButtonRole.AcceptRole,
    )


def confirm_quit_with_failed_discard(parent: QWidget) -> bool:
    return _confirm_choice(
        parent,
        object_name="history.unresolved_discard_on_quit",
        icon=QMessageBox.Icon.Warning,
        title=_tr("History"),
        text=_tr(
            "The session could not be deleted and may still be in History after you quit."
        ),
        cancel_label=_tr("Cancel"),
        confirm_label=_tr("Quit anyway"),
    )


def confirm_delete_sessions(
    parent: QWidget,
    count: int,
    *,
    excluded_live: int = 0,
    collections: Sequence[str] = (),
) -> tuple[bool, bool]:
    title = (
        _tr("Delete this session?")
        if count == 1
        else _trn("Delete %n sessions?", count)
    )
    body = _tr(
        "Their transcripts and recordings will be deleted. Saved sentences and their audio stay."
    )
    if collections:
        warning = (
            _tr("This session will also be removed from: {collections}.")
            if count == 1
            else _tr("These sessions will also be removed from: {collections}.")
        )
        body += "\n\n" + warning.format(collections=", ".join(collections))
    if excluded_live:
        body += "\n\n" + _tr("Live sessions can't be deleted and were left out.")
    choice = QMessageBox(QMessageBox.Icon.Warning, title, title, parent=parent)
    choice.setObjectName("history.confirm_delete_sessions")
    choice.setInformativeText(body)
    checkbox = QCheckBox(
        _tr("Also delete saved sentences from these sessions, with their audio"), choice
    )
    checkbox.setObjectName("history.confirm_delete_saved_sentences")
    checkbox.setChecked(False)
    choice.setCheckBox(checkbox)
    delete_btn = choice.addButton(_tr("Delete"), QMessageBox.ButtonRole.DestructiveRole)
    cancel_btn = choice.addButton(_tr("Cancel"), QMessageBox.ButtonRole.RejectRole)
    choice.setDefaultButton(cancel_btn)
    choice.setEscapeButton(cancel_btn)
    choice.exec()
    confirmed, delete_saved = choice.clickedButton() is delete_btn, checkbox.isChecked()
    choice.deleteLater()
    if parent.isVisible():
        parent.activateWindow()
    return confirmed, delete_saved


def _remove_from_collections(
    collections: CollectionStore | None,
    *,
    kind: CollectionKind,
    lang: str,
    item_id: str,
) -> None:
    if collections is not None:
        collections.remove_item(kind, lang, item_id)


def _delete_members(
    archive: SessionIndex,
    members: Sequence[SessionHeader],
    supersede: Callable[[str], None] | None,
) -> list[DeletedSession]:
    deleted: list[DeletedSession] = []
    for member in members:
        if supersede is not None:
            supersede(member.id)
        try:
            snap = archive.delete_session_for_undo(member.id)
        except HistoryDeleteError:
            failed: list[DeletedSession] = []
            for item in deleted:
                try:
                    archive.restore_session(item)
                except HistoryRestoreError:
                    failed.append(item)
            return failed
        if snap is not None:
            deleted.append(snap)
    return deleted


def _unsave_sentences(
    vocabs: Sequence[Vocabulary], deleted: Sequence[DeletedSession]
) -> list[tuple[Vocabulary, SavedSentence]]:
    ids = {item.header.id for item in deleted}
    return [
        (v, s)
        for v in vocabs
        for sid in ids
        for s in v.sentences_saved_in(sid)
        if (v.unsave_sentence(s.id, keep_clip=True) or True)
    ]


def _restore_batch(
    archive: SessionIndex,
    deleted: Sequence[DeletedSession],
    removed: Sequence[tuple[Vocabulary, SavedSentence]],
) -> tuple[list[DeletedSession], list[tuple[Vocabulary, SavedSentence]]]:
    failed: list[DeletedSession] = []
    for item in deleted:
        try:
            archive.restore_session(item)
        except HistoryRestoreError:
            failed.append(item)
    failed_ids = {item.header.id for item in failed}
    remaining: list[tuple[Vocabulary, SavedSentence]] = []
    for v, s in removed:
        if s.session_id in failed_ids:
            remaining.append((v, s))
        else:
            v.restore_sentence(s)
    return failed, remaining


def delete_sessions_flow(page: HistoryPage, session_ids: Sequence[str]) -> None:
    if page._editing:
        page._editing = False
        page._delegate.editing_row, page._delegate.editing_title_h = None, 0
    members_by_id = dict(page._index.members)
    for sid in session_ids:
        if sid not in members_by_id and (resolved := page._index.resolve_members(sid)):
            members_by_id.update(
                dict.fromkeys((sid, *(m.id for m in resolved)), resolved)
            )
    plan = plan_session_deletion(session_ids, members_by_id, page._is_live)
    if not plan.members:
        if plan.excluded_live:
            show_toast(_tr("Live sessions can't be deleted."), page)
        return
    collections = collected_names_for(
        tuple(m.id for m in plan.members), page._session_collections
    )
    confirmed, delete_saved = page._confirm_delete_sessions(
        len(plan.members), excluded_live=plan.excluded_live, collections=collections
    )
    if not confirmed:
        return
    if page.session is not None and (
        page._open_session_ids & {m.id for m in plan.members}
    ):
        page._close_session()
    deleted = _delete_members(page.archive, plan.members, page._supersede_discard)
    if not deleted:
        show_toast(_tr("Could not delete the session. Try again."), page)
        return
    removed = _unsave_sentences(page._vocabularies(), deleted) if delete_saved else []
    for item in deleted:
        page.detach_deleted_session(item.header.id)
    page.refresh()
    offer_delete_undo(page, tuple(deleted), tuple(removed))


def offer_delete_undo(
    page: HistoryPage,
    deleted: tuple[DeletedSession, ...],
    removed_sentences: tuple[tuple[Vocabulary, SavedSentence], ...] = (),
) -> None:
    previous_undo, page._undo.finish = page._undo.finish, None
    if previous_undo is not None:
        previous_undo(False)
    session_ids = tuple(item.header.id for item in deleted)
    page._undo.session_ids = session_ids
    settled = False

    def finalize_sentences() -> None:
        for vocab, s in removed_sentences:
            vocab.delete_sentence_clip(s.id)
            _remove_from_collections(
                page.collections,
                kind=CollectionKind.SENTENCE,
                lang=s.spoken_language,
                item_id=str(s.id),
            )

    def finish(closing: bool = False) -> None:
        nonlocal settled
        if settled:
            return
        settled = True
        page._undo.clear_slots(session_ids, finish, undo, finalize_sentences)
        for item in deleted:
            lang = (
                item.header.languages.split(",", 1)[0].strip()
                if item.header.languages
                else ""
            )
            _remove_from_collections(
                page.collections,
                kind=CollectionKind.TRANSCRIPT,
                lang=lang,
                item_id=item.header.id,
            )
            if item.owns_audio_deletion:
                if closing and page.finish_deleted_recording_on_close is not None:
                    page.finish_deleted_recording_on_close(item.header.id)
                else:
                    page.finish_deleted_recording(item.header.id)
        finalize_sentences()
        if page._on_collections_changed is not None:
            page._on_collections_changed()

    def undo() -> None:
        nonlocal settled
        if page._undo.session_ids != session_ids:
            return
        settled = True
        page._undo.clear_slots(session_ids, finish, undo, finalize_sentences)
        if (active := current_toast()) is not None and active.text() == message:
            active.dismiss()
        failed, remaining = _restore_batch(page.archive, deleted, removed_sentences)
        page.refresh()
        if failed:
            offer_delete_undo(page, tuple(failed), tuple(remaining))

    page._undo.set_handlers(finish, undo, finalize_sentences)
    message = (
        _tr("Session deleted — Undo")
        if len(deleted) == 1
        else _trn("%n sessions deleted — Undo", len(deleted))
    )
    toast = show_toast(
        message, page, duration=UNDO_TOAST_SEC.value, action=undo, expired=finish
    )
    QTimer.singleShot(
        round(UNDO_TOAST_SEC.value * 1000),
        page,
        lambda: (
            finish()
            if (
                page._undo.session_ids != session_ids
                or current_toast() is not toast
                or toast.text() != message
            )
            else None
        ),
    )


def keep_choice_changed(page: HistoryPage) -> None:
    if page._pending_keep is not None:
        return
    page._show_keep_choice()
    page._refresh_pin_state()
    choice = page.keep_for.currentData()
    if choice is None:
        return
    needs_confirm = choice is KeepFor.NEVER and bool(
        page.archive.list_sessions(limit=1)
    )
    page.keep_question.setVisible(needs_confirm)
    if not needs_confirm and choice is not page._retention.keep_for:
        apply_retention(page, choice)


def apply_retention(page: HistoryPage, keep_for: KeepFor) -> None:
    page._retention = Retention(keep_for, page._retention.never_keep_from)
    if page._retention_changed is not None:
        page._retention_changed(page._retention)
    elif (setter := getattr(page.archive, "set_retention", None)) is not None:
        setter(page._retention)


def start_existing_action(
    page: HistoryPage, pending: Future[bool], *, keep: bool
) -> None:
    if keep:
        page._pending_keep, finished = pending, page._keep_finished
    else:
        page._pending_delete, finished = pending, page._delete_finished
    for w in (page.keep_for, page.keep_existing, page.delete_existing):
        w.setEnabled(False)
    pending.add_done_callback(finished.emit)


def existing_action_finished(
    page: HistoryPage, pending: Future[bool], *, keep: bool
) -> None:
    if pending is not (page._pending_keep if keep else page._pending_delete):
        return
    if keep:
        page._keep_deadline.stop()
        page._pending_keep = None
    else:
        page._pending_delete = None
    for w in (page.keep_for, page.keep_existing, page.delete_existing):
        w.setEnabled(True)
    try:
        succeeded = not pending.cancelled() and pending.result()
    except Exception:  # noqa: BLE001 - Future carries worker failure
        succeeded = False
    finish_existing_action(page, succeeded, keep=keep)


def finish_existing_action(page: HistoryPage, succeeded: bool, *, keep: bool) -> None:
    if not succeeded:
        if not keep:
            return
        with QSignalBlocker(page.keep_for):
            page.keep_for.setCurrentIndex(
                page.keep_for.findData(page._retention.keep_for)
            )
        page._show_keep_choice()
        page.keep_question.hide()
        if page._retention_display_changed is not None:
            page._retention_display_changed(page._retention.keep_for)
        return
    if not keep and page.prepare_delete_existing is None:
        cols = page.collections
        pinned = cols.pinned_session_ids() if cols is not None else ()
        page.archive.delete_unkept_sessions(pinned=pinned)
    choice = KeepFor.FOREVER if keep and page._finite_choice_pending else KeepFor.NEVER
    page._set_keep_choice(choice)
    apply_retention(page, choice)
    if not keep:
        page.refresh()
