"""Draws Ask. What it holds and does is in `model.py`."""
from __future__ import annotations

import threading
from typing import Any

from ...kit import markdown_text, widgets as w
from ...kit.chat import Composer, Transcript, bubble, question_leads
from ...kit.markdown import Markdown, RollingMarkdown
from .. import SETTLE_SECONDS, ConfirmCard
from . import attachments, rules
from .cards import DraftCard, announcement, confirm_card, report_card
from .model import AskModel, Chat, Turn
from .voice import Voice

Gdk, GLib, Gtk = w.Gdk, w.GLib, w.Gtk
REDRAW_MS = 60
COPIED_MS = 1500


class AskView(Gtk.Box):
    __gtype_name__ = "HarborAskView"

    def __init__(self, ctx: Any):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.ctx = ctx
        self.model = AskModel(ctx, self._changed)
        self.model.say, self.model.unlocked = self._say, lambda then: w.unlocked(then)
        self.voice = Voice(ctx, self._changed, self._heard)
        self._due = self._took = 0
        self._shown: list[tuple[Turn, tuple, Gtk.Widget]] = []
        self._open_details: set[int] = set()
        self._report: Turn | None = None
        self._live_key: Any = None
        self._answer_seen = False
        self._card: Any = None
        self._waits: dict[str, Any] = {}
        self._above: tuple = ()
        self._listed: list[str] = []
        self._offered: list[str] = []
        self._again: list[str] = []
        self._build()
        ctx.events.on("service", self._service)
        ctx.events.on("speaking", self.voice.spoke)
        ctx.events.on("abilities", self._abilities)
        ctx.events.on("hotkeys", self._shortcut)
        ctx.events.on("moved", self._moved)
        ctx.on_show(self._show)
        ctx.on_hide(self._hide)
        self._service(ctx.shell.service())
        self._draw()

    # ---- building

    def _build(self) -> None:
        m = self.model
        self.switcher = w.menu_button("New chat", self._chat_items, tip="Your recent chats")
        self.switcher.text_label.set_max_width_chars(34)
        self.hint = w.label("Type / for commands", "footnote", tone="muted", wrap=False)
        self.banner = w.vbox(spacing=8)
        self.eye = w.icon_button("eye", "Ask about what's on the screen", self.look, style="bare", glyph=18)
        self.mic = w.icon_button("mic", "Ask by voice", self.voice.toggle, style="bare", glyph=18)
        attach = w.icon_button("attach", "Attach a picture, a PDF or a document", self._choose, style="bare", glyph=17)
        self._abilities()
        self.composer = Composer(
            "Ask Harbor", "Ask anything…", changed=self._typed, submit=m.submit, stop=m.stop, arrow=m.arrow,
            files=self._files, picture=self._pasted, leading=(self.mic,), tools=(attach, self.eye),
            unattach=lambda: m.attach(None))
        self.commands = w.vbox(css="h-commands")
        self.hearing = w.working("")
        # Under the listening sign: the service's sentence when the hearing process runs unsandboxed.
        self.unsealed = w.label("", "footnote", tone="secondary")
        self.home = w.vbox(spacing=8)
        self.talk = Transcript()
        self.live = w.vbox(spacing=12)
        self.again = w.vbox(spacing=6)
        w.pack(self.talk.column, self.live, self.again)
        # The parts of the turn being answered. They stay in place, so nothing jumps as it changes.
        self.line = w.working("")
        self.card_slot, self.draft_slot = w.vbox(), w.vbox()
        self.thoughts = w.label("", "body", tone="muted", selectable=True)
        self.reasoning = w.Disclosure("Show reasoning", w.scroll(self.thoughts, 160))
        self.answer_slot = w.vbox()
        w.pack(self.live, self.line, self.card_slot, self.draft_slot, self.reasoning, self.answer_slot)
        self.dot = w.icon("dot", 16, "ok")
        self.state = w.label("", "footnote", tone="secondary", wrap=False)
        self.retry = w.button("Retry", self._restart, "small")
        self.vault_slot = w.vbox()          # the vault question, with the only two buttons that answer it
        self._vault_shown: Any = None
        self.lock_slot = w.vbox()           # the locked vault's unlock box, the only thing that unlocks it
        self._lock_shown: Any = None
        self.keys = w.label("", "footnote", tone="muted", wrap=False)
        w.classes(self.keys, "h-keys")
        w.pack(self, w.hbox(self.switcher, w.spacer(), self.hint), self.banner, self.composer, self.hearing,
               self.unsealed, self.commands, w.divider(), self.home, self.talk,
               self.vault_slot, self.lock_slot, w.hbox(self.dot, self.state, self.retry, w.spacer(), self.keys, spacing=6))

    def _abilities(self, _event: Any = None) -> None:
        """The service says what this computer can do once it has started."""
        self.eye.set_visible(self.ctx.can("look"))
        self.mic.set_visible(self.ctx.can("voice"))

    def _shortcut(self, _event: Any = None) -> None:
        """The desktop confirms the keys a moment after Harbor starts, so also while the card is open."""
        key = next((k for k in self.ctx.shell.hotkeys() if k.get("id") == "ask"), {})
        self.keys.set_text(key.get("keys", "") if key.get("state") == "on" else "")
        self.keys.set_visible(bool(self.keys.get_text()))

    def _chat_items(self) -> list:
        m = self.model
        items: list = [w.MenuItem(c.title, lambda c=c: m.open_chat(c), checked=c.id == m.session) for c in m.chats]
        return [w.MenuItem("New chat", self.new_chat, icon_name="compose"), *([None] if items else []), *items]

    # ---- opening and closing

    def _show(self) -> None:
        args = self.ctx.args
        self.model.name = str(self.ctx.setting("userName", "") or "")
        self._shortcut()
        self.model.refresh()
        if args.get("new"):
            self.model.new_chat()
        prompt = args.get("prompt")
        if isinstance(prompt, str):
            self.model.offer(prompt)
        saved = args.get("session")
        if isinstance(saved, str) and saved:
            self.model.open_chat(Chat(saved, str(args.get("title") or "")))
        self._draw()
        self._moved()
        if self.model.turns and not self.model.busy:
            self._to_reply()
        if args.get("voice"):
            self.voice.start()
        elif args.get("look"):
            self.look()
        else:
            self.composer.focus()

    def _moved(self, _event: Any = None) -> None:
        """What was under the pointer may not be what is there now."""
        self._in_sight("approval", self.model.pending, self.card_slot)
        self._in_sight("draft", self.model.draft, self.draft_slot)
        self._in_sight("vault", self.model.vault, self.vault_slot)
        self._in_sight("lock", self.model.lock, self.lock_slot)

    def _in_sight(self, which: str, card: Any, slot: Gtk.Box) -> None:
        """No yes counts until the card has been on the screen for a moment."""
        stop = self._waits.pop(which, None)
        if stop:
            stop()
        widget = slot.get_first_child()
        if card is not None:
            self.model.drawn(card, in_sight=False)
            if widget is not None:
                self._waits[which] = w.when_settled(
                    widget, widget.yes, SETTLE_SECONDS, lambda: self.model.drawn(card))

    def _hide(self) -> None:
        self.voice.cancel()

    def new_chat(self) -> None:
        self._report = None
        self.model.new_chat()
        self.composer.focus()

    def _service(self, event: dict) -> None:
        if event.get("state") != "ready":
            self.voice.speaking = False
        self.model.service_changed(event.get("state", "starting"), event.get("detail", ""), event.get("download_gb"),
                                   event.get("vault_question"), event.get("vault_locked"))

    def _restart(self) -> None:
        """The Retry button, which says Download when that is what it does. It never answers the vault."""
        self.retry.set_sensitive(False)

        def done(problem: str) -> None:
            self.retry.set_sensitive(True)
            if problem:
                self.ctx.notice(problem, bad=True)

        if self.model.vault or self.model.lock:
            done("")
        elif self.model.download_gb:
            self.ctx.shell.restart_service(done, download=True)
        else:
            self.ctx.shell.restart_service(done)

    # ---- what goes with a question

    def _typed(self, text: str) -> None:
        self.model.box = text
        self._changed()

    def _heard(self, text: str) -> None:
        if self.model.box.strip() or self.model.reading:
            self.model.box = (self.model.box.rstrip() + " " + text).strip()
            self._changed()
            return
        self.model.box = text
        self.model.submit(by_voice=True)

    def _choose(self) -> None:
        self.ctx.choose_files("Attach a file", self._files, patterns=attachments.PATTERNS)

    def _files(self, paths: list[str]) -> None:
        if not paths:
            return
        if len(paths) > 1:
            self.ctx.notice("Harbor takes one file with each question. It kept the first.")
        self._load(lambda: attachments.load(paths[0]))

    def _pasted(self, texture: Any) -> None:
        data = texture.save_to_png_bytes().get_data()
        self._load(lambda: attachments.from_png(data, "Pasted picture"))

    def _load(self, read: Any) -> None:
        """Reads off the main thread. Only the newest one counts."""
        self.model.attachment, self.model.reading = None, True
        self._loading = token = object()
        self._changed()

        def finish(found: Any, problem: str) -> bool:
            if self._loading is token and self.model.reading:
                self.model.attach(found)
                if problem:
                    self.ctx.notice(problem, bad=True)
                self.composer.focus()
            return GLib.SOURCE_REMOVE

        def work() -> None:
            try:
                found, problem = read(), ""
            except attachments.Refused as refused:
                found, problem = None, str(refused)
            except Exception:  # noqa: BLE001 - a broken file must not leave the box waiting
                found, problem = None, attachments.UNREADABLE
            GLib.idle_add(finish, found, problem)

        threading.Thread(target=work, name="harbor-attach", daemon=True).start()

    def look(self) -> None:
        def seen(result: dict) -> None:
            if not result.get("ok"):
                self.ctx.notice(result.get("reason") or "Harbor couldn't take the picture.", bad=True)
                return
            name = result.get("label") or "The screen"

            def use() -> None:
                self._load(lambda: attachments.from_png(result["image"], name, screen=result.get("label") or ""))

            if result.get("must_confirm"):
                self.ctx.confirm(ConfirmCard("Use this picture of the screen?", result.get("warning") or "",
                                             preview=name, allow="Use it", deny="Throw it away"),
                                 lambda answer: use() if answer else None)
            else:
                if result.get("warning"):
                    self.ctx.notice(result["warning"])
                use()

        self.ctx.shell.look("screen", seen)

    # ---- drawing

    def _changed(self) -> None:
        """Text can arrive hundreds of times a second; it is drawn about sixteen, and less often when
        drawing it is slow, so that a huge answer never takes more than a fifth of the window's time."""
        if not self._due:
            wait = max(REDRAW_MS, min(4 * self._took, 2000)) if self.model.answer else 0
            self._due = GLib.timeout_add(wait, self._redraw) if wait else GLib.idle_add(
                self._redraw, priority=GLib.PRIORITY_HIGH_IDLE)     # before GTK paints: a first frame can take long

    def _redraw(self) -> bool:
        self._due = 0
        began = GLib.get_monotonic_time()
        self._draw()
        self._took = (GLib.get_monotonic_time() - began) // 1000
        return GLib.SOURCE_REMOVE

    def _draw(self) -> None:
        m = self.model
        w.set_title(self.switcher, m.chat_title)
        self.composer.set_text(m.box)
        can_send = bool(m.box.strip() or m.attachment) and not m.reading
        self.composer.set_state(can_send, busy=m.busy)
        self.composer.set_attachment("Reading the file…" if m.reading else m.attachment.label if m.attachment else "")
        self.composer.set_queue(m.queue_label)
        self._draw_voice()
        self._draw_commands()
        self._draw_service()
        if not m.pending:
            self.ctx.attention_over()
        talking = bool(m.turns) or m.busy
        self.home.set_visible(not talking)
        self.talk.set_visible(talking)
        if talking:
            self._draw_turns()
            self._draw_live()
        else:
            self._draw_home()
            self._drop_turns()
        self._holds()
        self.ctx.resize()

    def _holds(self) -> None:
        m = self.model
        for reason, on in (("answer", m.in_flight), ("typed", bool(m.box.strip() or m.attachment or m.reading)),
                           ("draft", bool(m.draft and m.draft.editing)), ("voice", bool(self.voice.state or self.voice.speaking)),
                           ("report", self._report is not None)):
            (self.ctx.hold if on else self.ctx.release)(reason)

    def _draw_voice(self) -> None:
        state = self.voice.state
        self.hearing.set_visible(bool(state))
        self.hearing.words.set_text(self.voice.line)
        self.unsealed.set_text(self.voice.unsealed if state else "")
        self.unsealed.set_visible(bool(state and self.voice.unsealed))
        reading = self.voice.speaking and not state
        self.mic.set_active(bool(state) or reading)
        self.mic.set_icon("stop" if state == "listening" or reading else "mic")
        self.mic.set_tip("Stop reading aloud" if reading else "Finish" if state == "listening" else "Cancel" if state else "Ask by voice")

    def _draw_commands(self) -> None:
        m = self.model
        found = [] if m.attachment else rules.suggestions(m.box, m.commands)
        chosen = rules.match(m.box, m.commands)
        self.commands.set_visible(bool(found))
        names = [c.name + ("*" if c is chosen else "") for c in found]
        if names == self._listed:
            return
        self._listed = names
        w.clear(self.commands)
        for command in found:
            def press(_b, command=command):
                m.box = ""
                m.run(command)

            name = w.label(command.title, "body", mono=True, wrap=False)
            name.set_size_request(96, -1)
            line = w.hbox(name, w.label(command.summary, "body", tone="secondary", wrap=False, expand=True),
                          w.label("↩", "footnote", tone="muted") if command is chosen else None, spacing=10)
            row = Gtk.Button(child=line, css_classes=["h-menu-item"])
            w.spoken(row, f"{command.title}: {command.summary}")
            row.connect("clicked", press)
            self.commands.append(row)

    def _draw_service(self) -> None:
        m = self.model
        words = {"ready": "Ready", "starting": m.service_detail or "Starting Harbor…",
                 "down": m.service_detail or "Harbor's service isn't running"}[m.service]
        tone = {"ready": "ok", "starting": "warn", "down": "warn" if m.download_gb else "bad"}[m.service]
        ask = m.vault if m.service == "down" else None
        lock = m.lock if m.service == "down" else None
        if ask:
            words, tone = "Harbor is waiting for your answer", "warn"
        elif lock:
            words, tone = "Harbor's vault is locked", "warn"
        self._draw_vault(ask)
        self._draw_lock(lock)
        if m.service == "ready" and m.busy:
            words, tone = "Working", "primary"
        self.state.set_text(words)
        for each in ("ok", "warn", "bad", "primary"):
            w.toggle_class(self.dot, f"h-{each}", each == tone)
        self.retry.set_visible(m.service == "down" and not ask and not lock)
        w.set_title(self.retry, f"Download {m.download_gb:.1f} GB" if m.download_gb else "Retry")

    def _draw_vault(self, ask: Any) -> None:
        """New buttons for each question, never the Retry button retitled: a click meant for what was
        there before lands on a button that waits, and counts for nothing."""
        if ask is self._vault_shown:
            return
        self._vault_shown = ask
        w.clear(self.vault_slot)
        if ask is not None:
            q = ask.question
            no = w.button(q["no"], lambda: self.model.answer_vault(False, of=ask))
            yes = w.button(q["yes"], lambda: self.model.answer_vault(True, of=ask), "primary")
            for button in (no, yes):
                button.set_receives_default(False)
                button.set_focus_on_click(False)
            box = w.card(w.label(q["title"], "callout", weight="semibold"),
                         w.label(q["text"], "footnote", tone="secondary"), w.hbox(w.spacer(), no, yes), style="ready")
            w.spoken(box, f"{q['title']} {q['text']}")
            box.yes = [no, yes]      # both wait: Not now drops the request, which is an answer too
            self.vault_slot.append(box)
        self._in_sight("vault", ask, self.vault_slot)

    def _draw_lock(self, lock: Any) -> None:
        """A new box for each time Harbor asks, so what was typed for the last one never goes with the
        next. The fields hide what is typed, and are emptied as soon as it is sent."""
        if lock is self._lock_shown:
            return
        self._lock_shown = lock
        w.clear(self.lock_slot)
        if lock is not None:
            recovery = lock.needs == "recovery"
            first = Gtk.PasswordEntry(show_peek_icon=True, hexpand=True)
            first.props.placeholder_text = "Recovery key" if recovery else "Your password file's passphrase"
            w.spoken(first, first.props.placeholder_text)
            fields = [first]
            if recovery and lock.passphrase_too:
                second = Gtk.PasswordEntry(show_peek_icon=True, hexpand=True)
                second.props.placeholder_text = "Your password file's passphrase"
                w.spoken(second, second.props.placeholder_text)
                fields.append(second)

            def send() -> None:
                typed = [field.get_text() for field in fields]
                if self.model.unlock(typed[0], typed[1] if len(typed) > 1 else None, of=lock):
                    for field in fields:
                        field.set_text("")

            for field in fields:
                field.connect("activate", lambda _field: send())
            opens = w.button("Open", send, "primary")
            opens.set_receives_default(False)
            opens.set_focus_on_click(False)
            other = (w.button("Use the recovery key instead", lambda: self.model.use_recovery_key(of=lock))
                     if lock.recovery and not recovery else None)
            words = self.model.service_detail
            box = w.card(w.label("Harbor's vault is locked", "callout", weight="semibold"),
                         w.label(words, "footnote", tone="secondary") if words else None,
                         *fields, w.hbox(other, w.spacer(), opens), style="ready")
            w.spoken(box, f"Harbor's vault is locked. {words}".strip())
            box.yes = [opens]
            self.lock_slot.append(box)
        self._in_sight("lock", lock, self.lock_slot)

    def _suggestions(self, box: Gtk.Box, questions: list[str]) -> None:
        for i in range(0, len(questions), 2):
            pair = [w.button(q, lambda q=q: self.model.pick(q), "suggestion") for q in questions[i:i + 2]]
            line = Gtk.Box(spacing=8, homogeneous=True)
            for each in pair:
                each.set_hexpand(True)
                line.append(each)
            if len(pair) == 1:
                line.append(Gtk.Box())
            box.append(line)

    def _draw_home(self) -> None:
        wanted = [rules.greeting(self.model.name), *self.model.starters]
        if wanted == self._offered and self.home.get_first_child():
            return
        self._offered = wanted
        w.clear(self.home)
        self.home.append(w.label(wanted[0] or "What can I help with?", "callout", tone="muted"))
        self._suggestions(self.home, wanted[1:])

    def _drop_turns(self) -> None:
        for _, _, widget in self._shown:
            self.talk.column.remove(widget)
        self._shown.clear()
        self._open_details.clear()
        self._again = []
        w.clear(self.again)
        self._clear_live()

    def _draw_turns(self) -> None:
        m = self.model
        before = len(self._shown)
        kept = 0
        for (turn, key, _), now in zip(self._shown, m.turns):
            if turn is not now or key != self._key(now):
                break
            kept += 1
        for _, _, widget in self._shown[kept:]:
            self.talk.column.remove(widget)
        del self._shown[kept:]
        for turn in m.turns[kept:]:
            after = self._shown[-1][2] if self._shown else None
            widget = bubble(turn.text) if turn.role == "user" else self._reply(turn)
            self.talk.column.insert_child_after(widget, after)
            self._shown.append((turn, self._key(turn), widget))
        if len(m.turns) != before and m.turns:
            if m.turns[-1].role == "user":
                self._answer_seen = False
                self.talk.to_end()
            elif not self._answer_seen:
                self._to_reply()
        offered = [] if m.busy or m.draft or self._report or m.turns[-1].role == "user" else m.starters[:2]
        if offered != self._again:
            self._again = offered
            w.clear(self.again)
            if offered:
                self.again.append(w.label("Try another", "footnote", tone="muted"))
                self._suggestions(self.again, offered)

    def _key(self, turn: Turn) -> tuple:
        return (turn.text, self.model.can_retry(turn), self._report is turn)

    def _say(self, words: str) -> None:
        card, turn = self.get_root(), self.model.turns and self.model.turns[-1]
        if card is not None:        # also while another page is in front, but not once the card or the chat is gone
            w.announce(card, words, still=lambda: card.get_mapped() and any(t is turn for t in self.model.turns))

    def _to_reply(self) -> None:
        """The question at the top and the answer reading down from it, never parked at its last line."""
        asked = next((s for s in reversed(self._shown) if s[0].role == "user"), None)
        if asked and question_leads(asked[0].text):
            self.talk.to(asked[2])
        elif self.model.answer:
            self.talk.to(self.answer_slot)
        elif self._shown:
            self.talk.to(self._shown[-1][2])

    def _reply(self, turn: Turn) -> Gtk.Widget:
        m = self.model
        box = w.vbox(spacing=6)
        if turn.error:
            box.append(w.hbox(w.icon("warning", 12, "bad"), w.label("Error", "footnote", tone="bad", weight="semibold"),
                              spacing=5))
        # What was read while it streamed is not written out a second time.
        rolls = turn.rolls and not self._answer_seen
        box.append((RollingMarkdown if rolls else Markdown)(turn.text, open_link=self.ctx.open_uri))
        turn.rolls = False
        if turn.error and turn.detail:
            box.append(w.label(turn.detail, "footnote", tone="muted", selectable=True))
        if m.can_retry(turn):
            box.append(w.button("Try again", lambda: m.try_again(turn), "chip"))
        copy = m.can_copy(turn)
        under = w.hbox(spacing=14)
        if copy:
            under.append(self._copy_button(copy))
        d = turn.details
        lines = [x for x in ([d.headline, d.reason] if d else []) if x] + turn.activity
        details = None
        if lines:
            text = w.label("\n".join(lines), "caption", tone="muted", mono=True, selectable=True)
            details = w.vbox(text, css="h-trace")
            details.set_visible(id(turn) in self._open_details)

            def toggle() -> None:
                shown = not details.get_visible()
                details.set_visible(shown)
                (self._open_details.add if shown else self._open_details.discard)(id(turn))
                arrow.set_icon("chevron-down" if shown else "chevron-right")
                w.say_expanded(button, shown)
                self.ctx.resize()

            button = w.button("Details", toggle, "link", icon_name="chevron-right",
                              tip="Model, timing and tool calls for this reply")
            arrow = button.get_child().get_first_child()
            if details.get_visible():
                arrow.set_icon("chevron-down")
            w.say_expanded(button, details.get_visible())
            under.append(button)
        if turn.details:
            under.append(w.button("Report a problem", lambda: self._set_report(turn), "link"))
        if under.get_first_child():
            box.append(under)
        if details is not None:
            box.append(details)
        if self._report is turn:
            from ... import cli, paths

            box.append(report_card(self.ctx, turn, cli.version(paths.layout()), lambda: self._set_report(None)))
        return box

    def _copy_button(self, text: str) -> Gtk.Widget:
        button = w.icon_button("copy", "Copy", style="bare", glyph=13)

        def back() -> bool:
            button.set_icon("copy")
            button.set_tip("Copy")
            return GLib.SOURCE_REMOVE

        def copy(_b) -> None:
            self.ctx.copy(text)
            button.set_icon("check")
            button.set_tip("Copied")
            GLib.timeout_add(COPIED_MS, back)

        button.connect("clicked", copy)
        return button

    def _set_report(self, turn: Turn | None) -> None:
        self._report = turn
        self._changed()
        if turn is not None:
            self.talk.to_end()

    # ---- the turn being answered

    def _clear_live(self) -> None:
        w.clear(self.answer_slot)
        self._live_key = None

    def _draw_live(self) -> None:
        m = self.model
        above = (len(m.turns), m.busy and not m.pending and not m.answer, m.pending and m.pending.action)
        if above != self._above:        # what stands above a draft has changed, so the draft moves
            self._above = above
            self._in_sight("draft", m.draft, self.draft_slot)
        self.line.set_visible(above[1])
        self.line.words.set_text(m.working_line)
        if self._card is not m.pending:
            self._card = m.pending
            w.clear(self.card_slot)
            if m.pending:
                card = confirm_card(m, m.pending)
                self.card_slot.append(card)
                w.announce(self, announcement(m.pending), urgent=True)
                self.talk.to_end()
            self._in_sight("approval", m.pending, self.card_slot)
        self.card_slot.set_visible(m.pending is not None)
        drawn = self.draft_slot.get_first_child()
        if m.draft is None or drawn is None or drawn.draft is not m.draft:
            w.clear(self.draft_slot)
            if m.draft:
                self.draft_slot.append(DraftCard(m, m.draft))
                self.talk.to_end()
            self._in_sight("draft", m.draft, self.draft_slot)
        else:
            drawn.update()
        self.draft_slot.set_visible(m.draft is not None)
        self.reasoning.set_visible(bool(m.reasoning))
        if self.thoughts.get_text() != m.reasoning:
            self.thoughts.set_text(m.reasoning)
        if not m.answer:
            self._clear_live()
        else:
            key = (m.queue.active, m.rolls)
            if key != self._live_key:
                self._clear_live()
                self._live_key = key
                if m.rolls:
                    self.answer_slot.append(RollingMarkdown(m.answer, open_link=self.ctx.open_uri))
                else:
                    self.answer_slot.append(Markdown("", open_link=self.ctx.open_uri))
                if not self._answer_seen:
                    self._answer_seen = True
                    self._to_reply()
            if not m.rolls:
                self.answer_slot.get_first_child().set_text(markdown_text.without_open_bold(m.answer))
        self.answer_slot.set_visible(bool(m.answer))
