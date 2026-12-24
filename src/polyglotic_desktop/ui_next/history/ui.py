"""UI construction, session-page hosting, menus, and tile sync for HistoryPage."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from functools import partial
from itertools import pairwise
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QEvent, QObject, QSignalBlocker, QSize, Qt
from PySide6.QtGui import QFocusEvent, QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QToolButton,
    QWidget,
)

from polyglotic_desktop.ui_next.explain import DescribedCombo
from polyglotic_desktop.ui_next.history.delegate import (
    HistoryItemDelegate,
    tile_background,
)
from polyglotic_desktop.ui_next.history.retention import (
    keep_choice_changed,
    keep_for_choices,
)
from polyglotic_desktop.ui_next.history.row_builder import display_source
from polyglotic_desktop.ui_next.history_groups import GroupTranscript, summarize
from polyglotic_desktop.ui_next.history_tile_actions import HistoryTileActions
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.form import column, fill, named, row
from polyglotic_desktop.ui_next.kit.line_actions import bind_window_keys
from polyglotic_desktop.ui_next.kit.list_chrome import action_button
from polyglotic_desktop.ui_next.kit.list_keys import (
    focus_is_typing,
    is_delete_key,
    is_undo_key,
)
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.views.history_tiles import (
    TILE_ACTION_INSET_PX,
    TILE_GAP_Y_PX,
    TILE_PAD_Y_PX,
    is_live_session,
)

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.history_page import HistoryPage


def _tr(text: str) -> str:
    return QApplication.translate("HistoryPage", text)


def _set_delegate_actions(
    page: HistoryPage, row: int | None, width: int, bottom: int
) -> None:
    d = page._delegate
    d.actions_row, d.actions_width, d.actions_bottom = row, width, bottom


def build_history_ui(
    page: HistoryPage,
    start_captioning: Callable[[], None] | None,
    open_keep_settings: Callable[[], None] | None,
    on_collection: Callable[[str], None] | None,
) -> None:
    root = column(page, spacing=0)
    page._pages = named(QStackedWidget(page), "history.pages")
    root.addWidget(page._pages, 1)
    page._index_page = QWidget(page._pages)
    page._pages.addWidget(page._index_page)
    layout = column(page._index_page, margins=(24, 18, 24, 16), spacing=8)
    page._index_layout = layout

    page._heading_label = named(QLabel(_tr("History")), "PageTitle")
    page.kept = named(QLabel(), role="Faint")
    page.change = action_button(_tr("Change"), "", kind="ghost")
    title = row()
    for title_item in (page._heading_label, page.kept, page.change):
        if title_item is page.kept:
            title.addStretch()
        title.addWidget(title_item, 0, Qt.AlignmentFlag.AlignVCenter)

    page.keep_for = DescribedCombo()
    for value, words, note in keep_for_choices():
        page.keep_for.add_choice(words, value, note)
    shown = page._shown_keep_for()
    page.keep_for.setCurrentIndex(page.keep_for.findData(shown))
    page._show_keep_choice()
    page.keep_for.hide()
    page.change.clicked.connect(
        open_keep_settings if open_keep_settings is not None else page.keep_for.show
    )

    page.keep_question = named(QWidget(), "history.keep_question")
    page.keep_question.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    page.delete_existing, page.keep_existing = (
        QPushButton(_tr("Delete them")),
        QPushButton(_tr("Keep them")),
    )
    row(
        QLabel(_tr("Delete the sessions already kept?")),
        page.delete_existing,
        page.keep_existing,
        1,
        parent=page.keep_question,
        margins=(12, 8, 12, 8),
    )
    page.keep_question.hide()

    page.search = named(QLineEdit(), spoken=_tr("Search history"))
    page.search.setPlaceholderText(_tr("Search names, notes, key words and transcript"))
    page.has_saved = named(
        QToolButton(), "history.filter.has_saved", kind="ghost", chip=True
    )
    page.has_saved.setText(_tr("Has saved"))
    page.has_saved.setCheckable(True)
    page.has_saved.setCursor(Qt.CursorShape.PointingHandCursor)
    search_row = row()
    search_row.addWidget(page.search, 1)
    search_row.addWidget(page.has_saved)

    page.space = named(QLabel(), "history.space_used", role="Faint")
    page.search_match = named(QLabel(), role="Dim")
    page.search_match.hide()
    meta_bar = row(page.space, 1, page.search_match)

    page.list = named(QListWidget(), "HistoryList", _tr("Sessions"))
    page.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    page.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    page.list.setMouseTracking(True)
    page.list.viewport().setMouseTracking(True)
    page.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    page._delegate = HistoryItemDelegate(page.list)
    page.list.setItemDelegate(page._delegate)
    actions = page.tile_actions = HistoryTileActions(
        page.list.viewport(),
        on_open=page._open_tile,
        on_rename=page.rename_session,
        on_keep=page.toggle_keep_session,
        on_delete=page._delete_from_tile,
        on_collection=page._request_collection if on_collection is not None else None,
    )
    page._sync_local_keys()
    page._local_keys.watch(page, page._sync_local_keys)
    bind_window_keys(page._index_page, page._local_keys, page._window_key_bindings())
    for w in (page.list, page.list.viewport(), actions, *actions.buttons):
        w.installEventFilter(page)
    for a, b in pairwise(
        (page.change, page.search, page.has_saved, page.list, actions.rename_button)
    ):
        QWidget.setTabOrder(a, b)

    page.no_matches = named(
        QLabel(_tr("No matching sessions.")), "history.no_matches", role="Dim"
    )
    page.no_matches.hide()
    page.empty = QWidget()
    page.start_captioning = action_button(
        _tr("Start captioning"), "", clicked=start_captioning
    )
    empty_layout = fill(
        column(page.empty, margins=(0, 12, 0, 0), spacing=10),
        QLabel(_tr("Your captioned sessions will appear here.")),
    )
    empty_layout.addWidget(page.start_captioning, 0, Qt.AlignmentFlag.AlignLeft)
    empty_layout.addStretch()
    page.empty.hide()
    fill(
        layout,
        title,
        row(1, page.keep_for, spacing=0),
        page.keep_question,
        search_row,
        meta_bar,
        page.list,
        page.no_matches,
        page.empty,
    )

    for signal, slot in (
        (page.tile_actions.escape_pressed, page.list.setFocus),
        (page.list.customContextMenuRequested, page._show_row_menu),
        (page.search.textChanged, page._refilter),
        (page.has_saved.toggled, page._rebuild_rows),
        (page.keep_for.currentIndexChanged, lambda *_: keep_choice_changed(page)),
        (page.delete_existing.clicked, page._delete_existing),
        (page.keep_existing.clicked, page._keep_existing),
        (page.list.itemChanged, page._renamed),
        (page.list.itemDelegate().closeEditor, page._editor_closed),
        (page.list.itemActivated, page._activate_session),
        (page.list.currentItemChanged, page._selection_changed),
        (page.list.itemSelectionChanged, page._selection_changed),
        (page.list.verticalScrollBar().valueChanged, page._on_scroll),
    ):
        signal.connect(slot)


def build_row_menu(page: HistoryPage, session_id: str) -> QMenu:
    menu = QMenu(page)
    items: list[tuple[str, Callable[[], object]] | None] = [
        (_tr("Open"), lambda: page._open_tile(session_id)),
        (_tr("Rename"), lambda: page.rename_session(session_id)),
    ]
    if page._can_keep(session_id):
        items.append(
            (
                _tr("Unpin") if page._is_kept(session_id) else _tr("Keep"),
                lambda: page.toggle_keep_session(session_id),
            )
        )
    items.extend((None, (_tr("Delete"), lambda: page._delete_from_tile(session_id))))
    for entry in items:
        if entry is None:
            menu.addSeparator()
        else:
            menu.addAction(entry[0]).triggered.connect(entry[1])
    return menu


def open_session_page(
    page: HistoryPage,
    session_id: str,
    line: int | None = None,
    *,
    open_saved: bool = False,
    return_to: Callable[[], None] | None = None,
    allow_live_study: bool = True,
    pop_out: bool = False,
) -> bool:
    header = page.archive.get_session(session_id)
    if header is None:
        return False
    group = None
    members = page._index.resolve_members(session_id, header)
    names = {m.id: display_source(m, page._source_name) for m in members}
    if len(members) > 1:
        group = GroupTranscript(page.archive, members, names)
        if line is not None and (line := group.number(session_id, line)) is None:
            return False
        header = summarize(members, names, page._index.caption_counts)
    else:
        header = replace(header, source_id=names[header.id])
    is_live = any(is_live_session(m, page._is_live) for m in members)
    if (
        allow_live_study
        and is_live
        and line is None
        and not open_saved
        and page._open_live_session
        and page._open_live_session(session_id)
    ):
        return True
    if (check := getattr(page.archive, "check", None)) is not None:
        for m in members:
            check(m.id)
    selected, scroll = page._selected_id(), page.list.verticalScrollBar().value()
    embed, owner = page.parentWidget() is not None or page.isVisible(), page.window()
    playback, playback_id = page.playback_for(session_id), session_id
    if playback is None and group is not None:
        for m in members:
            if m.id != session_id and (other := page.playback_for(m.id)):
                playback, playback_id = other, m.id
                break
    session = SessionPage(
        page.archive,
        header,
        at_line=line,
        group=group,
        playback_session_id=playback_id,
        now=page._clock,
        zone=page._zone,
        owner=page._pages if embed else owner,
        as_window=not embed,
        session_state="live" if is_live else None,
        playback=playback,
        playback_for=page.playback_for if group is not None else None,
        delete_session=lambda: page.delete_session(session_id),
        save_folder=page._save_folder,
        look=page._caption_look() if page._caption_look is not None else None,
        learner=page._learner,
        card=page._card,
        say_it=page._say_it,
        line_speaker=page.line_speaker,
        saved_sentences=tuple(s for m in members for s in page._saved_sentences(m.id)),
        saved_sentences_for=page._saved_sentences,
        open_saved=open_saved,
        review_seen=header.id in page._seen_reviews,
        local_keys=page._local_keys,
        header_collapsed=page._session_header_collapsed,
    )
    session.header_collapsed_changed.connect(page.set_session_header_collapsed)
    page._seen_reviews.add(header.id)
    if line is not None and session.transcript.currentRow() < 0:
        session.close()
        session.deleteLater()
        return False

    def restore_origin() -> None:
        if page.session is not session:
            return
        detach_session(page, session)
        session.deleteLater()
        page.refresh_audio()
        if return_to is not None:
            return_to()
        else:
            page._restore_index(selected, scroll)
            if page.list.isVisible():
                if selected == session_id and selected in page._index.rows_by_id:
                    center = page.list.visualRect(page.list.currentIndex()).center()
                    if not page.list.viewport().rect().contains(center):
                        page.list.scrollToItem(page.list.currentItem())
                page.list.setFocus(Qt.FocusReason.OtherFocusReason)
        if owner.isVisible():
            owner.raise_()
            owner.activateWindow()

    page._close_session()
    page.session, page._open_session_ids = session, frozenset(m.id for m in members)
    session.collections = page.collections
    session._header_bar.set_collections(page._session_collections.get(session_id, ()))
    if page._on_collection is not None:
        session._header_bar.set_on_collection(
            partial(page._request_collection, session_id)
        )
    session.installEventFilter(page)
    session.links_wanted.connect(page.links_wanted)
    session.line_edited.connect(page.line_edited)
    session.pop_out_wanted.connect(lambda s=session: _pop_out(page, s))
    session.closed.connect(restore_origin)
    if pop_out:
        _pop_out(page, session)
    elif embed:
        if page._session_host_open is not None:
            page._session_host_open(session)
        else:
            page._pages.addWidget(session)
            page._pages.setCurrentWidget(session)
        session.transcript.setFocus(Qt.FocusReason.OtherFocusReason)
    else:
        session.show()
        session.activateWindow()
    return True


def _leave_session_page(page: HistoryPage, session: SessionPage) -> None:
    if page._session_host_close is not None:
        page._session_host_close(session)
    if page._pages.indexOf(session) >= 0:
        page._pages.removeWidget(session)
        page._pages.setCurrentWidget(page._index_page)


def _pop_out(page: HistoryPage, session: SessionPage) -> None:
    if page.session is session:
        _leave_session_page(page, session)
        session.pop_out()


def detach_session(page: HistoryPage, session: SessionPage) -> None:
    page.session, page._open_session_ids = None, frozenset()
    session.line_edited.disconnect(page.line_edited)
    session.removeEventFilter(page)
    _leave_session_page(page, session)


def clear_tile_actions(page: HistoryPage, *, keep_target: bool = False) -> None:
    prev = page._delegate.actions_row
    page._action_row = None
    _set_delegate_actions(page, None, 0, 0)
    if not keep_target:
        page.tile_actions.session_id = None
    for w in (page.tile_actions, page.tile_actions.rename_button):
        if not w.isHidden():
            w.hide()
    page._repaint_row(prev)


def sync_tile_actions(page: HistoryPage) -> None:
    row = page._active_action_row()
    sid = page._session_id_at(row) if row is not None else None
    if row is None or sid is None:
        if (
            page._action_row is not None
            or not page.tile_actions.isHidden()
            or not page.tile_actions.rename_button.isHidden()
        ):
            clear_tile_actions(page)
        return
    prev = page._delegate.actions_row
    page._action_row = row
    page.tile_actions.dress(tile_background(style.current(), active=True))
    page.tile_actions.sync(sid, can_keep=page._can_keep(sid), kept=page._is_kept(sid))
    rect, rename_btn = (
        page.list.visualItemRect(page.list.item(row)),
        page.tile_actions.rename_button,
    )
    if page.list.isVisible():
        if rect.isEmpty() or not rect.intersects(page.list.viewport().rect()):
            clear_tile_actions(page)
            return
        gap_y, inset = TILE_GAP_Y_PX.value, TILE_ACTION_INSET_PX.value
        card = rect.adjusted(0, gap_y, 0, -gap_y)
        x = max(card.left() + inset, card.right() - inset - page.tile_actions.width())
        title_h = page._delegate.title_height(page.list.font())
        y = card.top() + max(
            gap_y, TILE_PAD_Y_PX.value + (title_h - page.tile_actions.height()) // 2
        )
        page.tile_actions.move(x, y)
        actions_w = page.tile_actions.width() + inset + 8
        _set_delegate_actions(page, row, actions_w, y + page.tile_actions.height())
        if (
            laid := page._delegate.title_pencil_layout(
                rect,
                row,
                page.list.font(),
                actions_width=actions_w,
                pencil_size=rename_btn.sizeHint(),
            )
        ) is not None:
            rename_btn.setGeometry(laid[2])
    else:
        _set_delegate_actions(page, row, page.tile_actions.width() + 16, 0)
    for w in (page.tile_actions, rename_btn):
        if w.isHidden():
            w.show()
        w.raise_()
    if prev != row:
        page._repaint_row(prev)
    page._repaint_row(row)


def _over_tile_controls(page: HistoryPage) -> bool:
    return (page.tile_actions.isVisible() and page.tile_actions.underMouse()) or (
        page.tile_actions.rename_button.isVisible()
        and page.tile_actions.rename_button.underMouse()
    )


def handle_event_filter(page: HistoryPage, watched: QObject, event: QEvent) -> bool:
    kind = event.type()
    if watched is page.list.viewport():
        if kind == QEvent.Type.MouseMove:
            item = page.list.itemAt(cast(QMouseEvent, event).position().toPoint())
            hovered = (
                page.list.row(item)
                if item is not None and item.data(Qt.ItemDataRole.UserRole)
                else None
            )
            if hovered != page._hovered_row:
                old, page._hovered_row = page._hovered_row, hovered
                page._delegate.hovered_row = hovered
                page._repaint_row(old)
                page._repaint_row(hovered)
                sync_tile_actions(page)
        elif kind == QEvent.Type.Leave and not _over_tile_controls(page):
            page._clear_hover()
        elif kind == QEvent.Type.Resize:
            page.refresh_audio()
            if page._action_row is not None:
                sync_tile_actions(page)
        elif kind == QEvent.Type.Wheel and page.embedded_in_library:
            return _forward_wheel_to_scroll_area(page, cast(QWheelEvent, event))
    elif (
        watched in (page.tile_actions, page.tile_actions.rename_button)
        and kind == QEvent.Type.Leave
        and not page.list.viewport().underMouse()
        and not _over_tile_controls(page)
    ):
        page._clear_hover()
    elif watched is page.session and kind == QEvent.Type.KeyPress:
        key_event = cast(QKeyEvent, event)
        if not focus_is_typing() and is_undo_key(key_event) and page.undo_delete():
            key_event.accept()
            return True
    elif watched is page.list:
        if kind == QEvent.Type.KeyPress:
            return handle_list_key(page, cast(QKeyEvent, event))
        if kind == QEvent.Type.FocusIn:
            if (
                cast(QFocusEvent, event).reason() != Qt.FocusReason.MouseFocusReason
                and page._selected_id() not in page._index.rows_by_id
            ):
                page._select_first_session()
            sync_tile_actions(page)
        elif kind == QEvent.Type.FocusOut:
            sync_tile_actions(page)
    elif watched in page.tile_actions.buttons and kind in (
        QEvent.Type.FocusIn,
        QEvent.Type.FocusOut,
    ):
        sync_tile_actions(page)
    return False


def _forward_wheel_to_scroll_area(page: HistoryPage, event: QWheelEvent) -> bool:
    bar = page.list.verticalScrollBar()
    delta = event.angleDelta().y()
    at_edge = (
        bar.maximum() == 0
        or (delta > 0 and bar.value() <= bar.minimum())
        or (delta < 0 and bar.value() >= bar.maximum())
    )
    if not at_edge:
        return False
    parent = page.parentWidget()
    while parent is not None:
        if isinstance(parent, QScrollArea):
            QApplication.sendEvent(parent.viewport(), event)
            return True
        parent = parent.parentWidget()
    return False


def handle_list_key(page: HistoryPage, event: QKeyEvent) -> bool:
    if page._editing or focus_is_typing():
        return False
    if is_undo_key(event) and page.undo_delete():
        event.accept()
        return True
    if is_delete_key(event):
        page.delete_current()
        event.accept()
        return True
    if (
        event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        and (event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier)
        == Qt.KeyboardModifier.NoModifier
        and (item := page.list.currentItem()) is not None
        and bool(item.flags() & Qt.ItemFlag.ItemIsEnabled)
    ):
        page.list.itemActivated.emit(item)
        event.accept()
        return True
    return False


def start_rename(page: HistoryPage, session_id: str) -> None:
    row = page._index.rows_by_id.get(session_id)
    item = page.list.item(row) if row is not None else None
    if row is None or item is None or not item.data(Qt.ItemDataRole.UserRole):
        return
    if page.list.currentRow() != row:
        page.list.setCurrentRow(row)
    target_id = str(item.data(Qt.ItemDataRole.UserRole))
    with QSignalBlocker(page.list):
        item.setText(page._index.titles[target_id])
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
    page._editing, page.tile_actions.session_id = True, target_id
    clear_tile_actions(page, keep_target=True)
    page._delegate.editing_row = row
    page.list.editItem(item)
    if (editor := page.list.findChild(QLineEdit)) is not None:
        editor.setAccessibleName(_tr("Session name"))
        title_h = page._delegate.title_height(page.list.font())
        editor_h = max(editor.sizeHint().height(), title_h + 6)
        page._delegate.editing_title_h = editor_h
        hint = QSize(
            0,
            max(
                page._delegate.row_height(row) + max(0, editor_h - title_h),
                editor_h + TILE_PAD_Y_PX.value * 2,
            ),
        )
        with QSignalBlocker(page.list):
            item.setSizeHint(hint)
        page.list.doItemsLayout()
