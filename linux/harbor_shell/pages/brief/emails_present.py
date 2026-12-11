"""The Emails tab: every email at once, in three sections stacked as an accordion, worked out without a display.

Ported from ProactiveCards.swift (emailBoard, boardSection, sectionHeader, boardRow). One section is open, a
line per email; the others fold to a line naming who wrote. A click on a row opens its card above the board.
"""
from __future__ import annotations

from typing import Any, NamedTuple

from ...logic import proactive_actions as pa
from ...logic import proactive_models as pm
from . import ready_build as rb
from .ready_shapes import Board, BoardRow, Btn, Page, Section

Column = pm.EmailColumn


class Item(NamedTuple):
    """One email on the board: its page, its section and how its reply stands."""
    page: Any
    column: pm.EmailColumn
    reply: pm.ReplyState

    @property
    def id(self) -> str:
        return self.page.id


def items(env: rb.Env, pages: list[Any], todos: list[Any]) -> list[Item]:
    out = []
    for page in pages:
        if isinstance(page, pa.PageCard):
            out.append(Item(page, pm.column_card(page.value), pm.reply_state_card(page.value)))
        elif isinstance(page, pa.PageEmail):
            out.append(Item(page, pm.column_thread_todos(page.value, todos, env.now), pm.reply_state_thread(page.value)))
        else:
            out.append(Item(page, pm.column_todo(page.value, env.now), pm.ReplyState.NONE))
    return out


def text(env: rb.Env, item: Item) -> tuple[str, str]:
    """A row's sender and its gist of the email (never of a drafted reply)."""
    page = item.page
    if isinstance(page, pa.PageCard):
        sender = pm.card_sender(page.value).name
        return sender, pm.row_gist_card(page.value, pm.card_thread(page.value, env.threads), sender)
    if isinstance(page, pa.PageEmail):
        return page.value.shown_who, pm.row_gist_thread(page.value, page.value.shown_who)
    return page.value.shown_who, pm.row_gist_todo(page.value, page.value.shown_who)


def opened_page(env: rb.Env, item: Item) -> Page:
    """The opened email's own card: its ✕ closes it back to the board."""
    only = [item.id]
    if isinstance(item.page, pa.PageCard):
        return rb.card_page(env, item.page.value, only, True)
    if isinstance(item.page, pa.PageTodo):
        return rb.todo_page(env, item.page.value, only, True)
    return rb.email_page(env, item.page.value, only, True)


def section(env: rb.Env, column: pm.EmailColumn, mine: list[Item], texts: dict[str, tuple[str, str]], open_: bool,
            email_open: bool, expanded: bool) -> Section:
    drafted = sum(1 for i in mine if i.reply is pm.ReplyState.DRAFTED)
    preview = pm.sender_preview([texts[i.id][0] for i in mine])
    names = ", ".join(preview.names) + (f" +{preview.more}" if preview.more > 0 else "")
    limit = pm.section_rows(email_open)
    shown = pm.rows_shown(len(mine), limit)
    visible = mine if expanded else mine[:shown.shown]
    opened = env.actions.email_hero_id
    rows = tuple(BoardRow(
        i.id, texts[i.id][0], texts[i.id][1], i.reply is pm.ReplyState.DRAFTED, i.id == opened,
        rb.say(pm.reply_mark_help(i.reply) or (pm.CLOSE_EMAIL if i.id == opened else "Open this email")),
        pm.row_spoken(i.reply, texts[i.id][0], texts[i.id][1]),
        "Closes it" if i.id == opened else "Opens it above the board") for i in visible) if open_ else ()
    more = None
    if open_ and shown.more > 0:
        more = Btn("section_more", arg=column.value, style="link",
                   label="Show fewer" if expanded else f"{shown.more} more")
    return Section(column.value, column.title, len(mine), pm.section_drafted(column, drafted) or "", open_,
                   column is Column.ACT_NOW, names, column.empty, column.help,
                   pm.section_spoken(column, len(mine), drafted, open_),
                   "" if not mine else "Folds this section" if open_ else "Opens this section", rows, more)


class Built(NamedTuple):
    board: Board
    counts: dict[pm.EmailColumn, int]
    opened_column: pm.EmailColumn | None


def board(env: rb.Env, pages: list[Any], todos: list[Any], expanded: set[str]) -> Built:
    all_items = items(env, pages, todos)
    opened = next((i for i in all_items if i.id == env.actions.email_hero_id), None)
    counts = {c: sum(1 for i in all_items if i.column is c) for c in pm.EMAIL_COLUMNS}
    shown = pm.shown_section(pm.section_choice(env.actions.email_section), counts)
    texts = {i.id: text(env, i) for i in all_items}
    sections = tuple(section(env, c, [i for i in all_items if i.column is c], texts, c is shown, opened is not None,
                             c.value in expanded) for c in pm.EMAIL_COLUMNS)
    return Built(Board(opened_page(env, opened) if opened is not None else None, sections), counts,
                 opened.column if opened is not None else None)
