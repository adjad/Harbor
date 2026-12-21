"""read_browser_page and browser_action: what a conversation can do in the paired browser.

IMPORTANT rules:
- turn.current() comes first in both, and again after a card was answered.
- Everything the extension sends is data a page wrote. Its shape is checked here, it is
  fenced for the model, and its addresses are judged here too, whatever the extension said.
- An action runs only as settled for its card: settle() asks the page what the element is now,
  the card shows that, and the extension acts only if it is still so.
- Whatever might submit something shows where it goes and everything that goes, or is refused.
- An action whose answer was lost is reported as unknown and not repeated.
- A receipt never holds a word the page wrote, and its outcome is typed (registry._BrowserResult),
  because a page could otherwise name a button so that Harbor misreads what happened.
"""
from __future__ import annotations

import asyncio
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from service.browser.link import turn as turns
from service.browser.link.listener import LINK, LostAnswer, NotConnected, Refused, Session
from service.tools.registry import browser_result, host_bound_arg, is_host_bound, not_done, register

READ_S, ACT_S = 20.0, 30.0
SLICE = 12_000                      # characters of a page given to the model at a time
MAX_ELEMENTS = 80
MAX_TYPED = 8_000
NOT_CONNECTED = ("No browser is connected to Harbor right now. Open the browser you connected, or connect one "
                 "in Harbor's Settings.")
PRIVATE = "That address is on this computer or a private network, so Harbor leaves it alone."
UNKNOWN = ("(unknown: the browser was asked and did not answer, so it may or may not have happened. Do NOT do it "
           "again. Tell the user to look at the page.)")
UNKNOWN_SAID = ("The browser stopped answering, so Harbor can't tell whether it {}. "
                "Look at the page before you ask for it again.")
_KINDS = ("link", "button", "field", "choice")
_WHY = {
    "no_tab": "That tab isn't open any more.",
    "not_allowed": ("Harbor isn't allowed on that site. To allow it, open the page, choose Harbor's button in "
                    "the browser, then Allow on this site."),
    "private": PRIVATE,
    "changed": "The page changed, so nothing was done. Ask again, and Harbor will read it first.",
    "gone": "That part of the page is gone, so nothing was done. Ask again, and Harbor will read the page first.",
    "forbidden": "Harbor doesn't touch that kind of field or button. It has to be done by hand.",
    "unsupported": "The Harbor extension can't do that. It may need an update.",
}
# Words that make a button more than a click, whatever the extension says about it.
_SENDS = re.compile(r"\b(?:send|post|publish|submit|buy|order|pay|purchase|book|confirm|reply|share|place|donate|"
                    r"subscribe|apply|transfer|checkout|check out|sign up|register|approve|authorize|authorise|withdraw|"
                    r"allow|log in|login|sign in|agree|accept|grant)\b"
                    # The same words on pages in other languages. A button the list misses is still
                    # shown on a card before it is pressed; these make the card say what it does.
                    r"|(?<![^\W\d_])(?:comprar|pagar|enviar|confirmar|reservar|pedir|publicar|aceptar|aceitar|acheter|payer|envoyer|commander|confirmer|r[eé]server|publier|valider|accepter|kaufen|bezahlen|zahlen|senden|absenden|bestellen|best[aä]tigen|buchen|ver[oö]ffentlichen|akzeptieren|acquista|compra|paga|invia|conferma|prenota|ordina|accetta|kopen|betalen|versturen|verzenden|bevestigen|boeken|k[oö]p|betala|skicka|bekr[aä]fta|kup|zap[lł]a[cć]|wy[sś]lij|potwierd[zź]|sat[iı]n al|[oö]de|g[oö]nder|onayla)(?![^\W\d_])"
                    r"|(?:купить|оплатить|отправить|подтвердить|заказать|опубликовать|购买|購買|支付|付款|提交|确认|確認|下单|下單|发送|發送|发布|購入|注文|送信|予約|投稿|구매|결제|보내기|제출|확인|주문|شراء|ادفع|إرسال|تأكيد|खरीदें|भुगतान|भेजें)", re.I)


class Stop(Exception):
    """Nothing was done. str() says why, to the person; `model` says it to the model, when the
    model can do something about it that the person can't."""

    def __init__(self, why: str, model: str = ""):
        super().__init__(why)
        self.model = model or why


@dataclass
class Reading:
    session: Session
    tab: int
    page: str
    url: str
    title: str
    text: str
    elements: dict[str, dict]
    partial: bool
    at: int = 0                     # how much of the text the model has been given


@dataclass
class Settled:
    """What one card shows, and exactly what is then sent."""
    session: Session
    do: str
    args: dict
    card: str
    done: str                       # "pressed the button": Harbor's own words, none of the page's
    shown: bool = False


# -- what the extension says, checked ------------------------------------------------------

def _line(value: Any, limit: int) -> str:
    """One line of visible text: no control, bidirectional or invisible characters."""
    text = value if isinstance(value, str) else ""
    text = "".join(c if c.isprintable() else " " for c in text[:limit * 4])
    return " ".join(text.split())[:limit]


def _clean(text: str) -> str:
    from service.safety import browser_policy
    from service.safety.redaction import scrub
    from service.tools.imessage_tools import redact_secret_values
    scrubbed = redact_secret_values(scrub(text)[0])
    return str(browser_policy.redact_browser_snapshot({"text": scrubbed}).get("text", scrubbed))


async def public_address(url: Any) -> str:
    """The address in ASCII, when it is http(s) and every address its name has is public."""
    from service.study import fetch
    if not isinstance(url, str) or len(url) > 4000 or any(c <= " " or c == "\x7f" or c == "\\" for c in url):
        raise Stop("That isn't an address Harbor can open.")
    try:
        parts = urlsplit(url)
        port, host = parts.port, (parts.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
    except (ValueError, UnicodeError):
        raise Stop("That isn't an address Harbor can open.") from None
    if parts.scheme.lower() not in ("http", "https") or not host or "@" in parts.netloc:
        raise Stop("Harbor opens only http and https addresses, with no name or password in them.")
    if (fetch.ip_literal(host) or "." not in host or not re.fullmatch(r"[a-z0-9._-]{1,253}", host)
            or host.endswith((".localhost", ".local", ".internal", ".home.arpa", ".lan", ".intranet"))):
        raise Stop(PRIVATE)
    try:
        found = await asyncio.wait_for(fetch.resolver(host), 5)
    except (OSError, UnicodeError, asyncio.TimeoutError):
        raise Stop("Harbor couldn't check where that address leads, so it left it alone.") from None
    if not found or not all(fetch.public_address(str(a).split("%", 1)[0]) for a in found):
        raise Stop(PRIVATE)
    from urllib.parse import quote
    safe = "%/:?#[]@!$&'()*+,;=~-._"
    return urlunsplit((parts.scheme.lower(), host + (f":{port}" if port else ""), quote(parts.path or "/", safe=safe),
                       quote(parts.query, safe=safe), quote(parts.fragment, safe=safe)))


def _element(raw: Any) -> dict:
    """An element as the extension described it, or Stop when it has another shape."""
    if (not isinstance(raw, dict) or not set(raw) <= {"ref", "kind", "label", "site", "url", "options", "submits", "form"}
            or not isinstance(raw.get("ref"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", raw["ref"])
            or raw.get("kind") not in _KINDS or not isinstance(raw.get("label"), str) or len(raw["label"]) > 1000
            or not isinstance(raw.get("site"), str) or type(raw.get("submits")) is not bool
            or not isinstance(raw.get("options", []), list)
            or not all(isinstance(o, str) for o in raw.get("options", []))):
        raise Stop("The Harbor extension's answer made no sense, so nothing was done.")
    return raw


def _failed(error: Exception) -> str:
    if isinstance(error, Refused):
        return _WHY.get(error.code, "The browser couldn't do that, so nothing was done.")
    if isinstance(error, LostAnswer):
        return "The browser didn't answer."
    return str(error) or NOT_CONNECTED


def _session() -> Session:
    if not LINK.sessions:
        raise Stop(NOT_CONNECTED)
    return list(LINK.sessions.values())[-1]


def _which(session: Session) -> str:
    """The card's line saying which browser, when more than one is connected."""
    if len(LINK.sessions) < 2:
        return ""
    mine = session.pairing
    same = sum(other.pairing.name == mine.name for other in LINK.sessions.values())
    since = time.strftime(", connected to Harbor on %Y-%m-%d at %H:%M", time.localtime(mine.paired_at))
    return f"In the browser named {mine.name}{since if same > 1 else ''}\n"


# -- reading ---------------------------------------------------------------------------------

async def _tabs(turn: turns.Turn) -> str:
    turn.tabs = []
    lines = []
    for session in list(LINK.sessions.values()):
        found = await LINK.ask(session, "tabs", {}, READ_S)
        for tab in (found if isinstance(found, list) else [])[:50]:
            if isinstance(tab, dict) and type(tab.get("tab")) is int:
                turn.tabs.append((session, tab["tab"]))
                lines.append(f"{len(turn.tabs)}. {_line(tab.get('title'), 120)} ({_line(tab.get('url'), 200)})"
                             + (", in front" if tab.get("active") is True else ""))
    if not lines:
        return "No open tab is on a site the person has allowed Harbor on."
    return _fenced(_clean("\n".join(lines)))


def _fenced(text: str) -> str:
    from service.tools.untrusted import WEB_PAGE, fence
    return fence(text, WEB_PAGE)


async def _read(session: Session, tab: int | None) -> Reading:
    raw = await LINK.ask(session, "read", {"tab": tab}, READ_S)
    if (not isinstance(raw, dict) or type(raw.get("tab")) is not int or not isinstance(raw.get("page"), str)
            or not isinstance(raw.get("text"), str) or not isinstance(raw.get("elements"), list)):
        raise Stop("The Harbor extension's answer made no sense, so nothing was read.")
    url = await public_address(raw.get("url"))
    text, following, rounds = raw["text"], raw.get("next"), 0
    while type(following) is int and rounds < 4:
        more = await LINK.ask(session, "more", {"tab": raw["tab"], "page": raw["page"], "from": following}, READ_S)
        if not isinstance(more, dict) or not isinstance(more.get("text"), str):
            break
        text, following, rounds = text + more["text"], more.get("next"), rounds + 1
    elements = {}
    for item in raw["elements"][:MAX_ELEMENTS]:
        element = _element(item)
        elements[element["ref"]] = element
    return Reading(session, raw["tab"], raw["page"], url, _line(raw.get("title"), 200), _clean(text), elements,
                   raw.get("partial") is True or type(following) is int)


def _shown(reading: Reading) -> str:
    """The next part of the page for the model, with its links and buttons after the first."""
    first = reading.at == 0
    part = reading.text[reading.at:reading.at + SLICE]
    reading.at += len(part)
    lines = [f"{reading.title}\n{reading.url}\n"] if first else []
    lines.append(part or "(No more text.)")
    if first and reading.elements:
        lines.append("\nLinks, buttons and fields, by ref:")
        for ref, e in reading.elements.items():
            lines.append(f"[{ref}] {e['kind']}: {_clean(_line(e['label'], 120)) or '(no words)'}"
                         + (f" -> {_line(e.get('url'), 200)}" if e["kind"] == "link" else "")
                         + (f" (choices: {', '.join(_line(o, 40) for o in e['options'][:20])})" if e.get("options") else ""))
    note = ""
    if reading.at < len(reading.text):
        note = "\nThere is more text: call read_browser_page with more=true."
    elif reading.partial:
        note = "\nHarbor could not read all of this page. Say so if it matters."
    return _fenced("\n".join(lines)) + note


async def read_browser_page(tab: int = 0, list_tabs: bool = False, more: bool = False, scroll: str = "") -> str:
    try:
        turn = turns.current()
        session = _session()
        if list_tabs:
            result = await _tabs(turn)
        elif more:
            if turn.reading is None:
                raise Stop("No page was read in this answer yet.")
            result = _shown(turn.reading)
        else:
            number = None
            if tab:
                if not 0 < tab <= len(turn.tabs):
                    raise Stop("There is no tab with that number. List the tabs first.")
                session, number = turn.tabs[tab - 1]
            elif scroll and turn.reading is not None:
                session, number = turn.reading.session, turn.reading.tab
            if scroll:
                if scroll not in ("up", "down") or turn.reading is None or turn.reading.tab != number:
                    raise Stop("Read the page before scrolling it up or down.")
                await LINK.ask(session, "scroll", {"tab": number, "page": turn.reading.page, "to": scroll}, READ_S)
            reading = await _read(session, number)
            turns.current()             # the turn may have ended while the browser answered
            turn.reading = reading
            result = _shown(reading)
    except (Stop, turns.NotAllowed) as why:
        return browser_result(f"(nothing was read: {getattr(why, 'model', why)})", "failed")
    except (NotConnected, Refused, LostAnswer) as why:
        return browser_result(f"(nothing was read: {_failed(why)})", "failed")
    turn.read = True
    return browser_result(result, "succeeded")


# -- acting ----------------------------------------------------------------------------------

async def settle(args: dict) -> tuple[dict, str | None]:
    """Before the card: (the call bound to what its card will show, None), or (args, why no
    card is shown). The agent loop calls it inside turn.running()."""
    args = {k: v for k, v in args.items() if k != "settled"}
    try:
        turn = turns.current()
        made = await _settle(turn, args)
        turns.current()
    except (Stop, turns.NotAllowed) as why:
        return args, not_done(f"(not done: {getattr(why, 'model', why)})", question=str(why))
    except (NotConnected, Refused, LostAnswer) as why:
        # Only questions were asked of the page, so nothing was done.
        return args, not_done(f"(not done: {_failed(why)})", question=_failed(why))
    made.card = _which(made.session) + made.card
    key = secrets.token_hex(16)
    turn.settled[key] = made
    return {**args, "settled": host_bound_arg(key)}, None


async def _settle(turn: turns.Turn, args: dict) -> Settled:
    action = args.get("action")
    if action == "open":
        url = await public_address(args.get("url"))
        return Settled(_session(), "open", {"url": url}, f"Open in your browser:\n{url}", "opened the address")
    reading: Reading | None = turn.reading
    if reading is None:
        raise Stop("Harbor hasn't read that page in this answer, so nothing was done. Ask it to read the page first.",
                   "Read the page first, then choose something on it by its ref.")
    if args.get("ref") not in reading.elements:
        raise Stop("Harbor couldn't find that on the page, so nothing was done.",
                   "Nothing on the page that was read has that ref. Read the page again.")
    where = {"tab": reading.tab, "page": reading.page, "ref": args["ref"]}
    element = _element(await LINK.ask(reading.session, "describe", where, READ_S))
    # The site on the card is the one checked here when the page was read, not the page's word.
    site = "{0.scheme}://{0.netloc}".format(urlsplit(reading.url))
    if element["ref"] != args["ref"] or element["site"] != site:
        raise Stop(_WHY["changed"])
    label = f"\u201c{_line(element['label'], 1000) or '(no words)'}\u201d"        # the page's words, in quotes
    where["expect"] = element
    if action == "click":
        return await _settle_click(reading, element, where, label, site)
    if action == "type":
        from service.safety import browser_policy
        if browser_policy.is_sensitive_field({"label": element.get("label", ""), "field_type": element.get("kind", "")}):
            raise Stop(_WHY["forbidden"])
        text = args.get("text")
        if element["kind"] != "field" or not isinstance(text, str) or not text or len(text) > MAX_TYPED:
            raise Stop("Only a text field can be typed in, with up to 8,000 characters.")
        if any(c != "\n" and c != "\t" and not c.isprintable() for c in text):
            raise Stop("That text has invisible characters in it.")
        return Settled(reading.session, "type", {**where, "text": text},
                       f"Type on {site}\nIn the field the page calls {label}\nThis replaces what is in the field now.\n\n{text}",
                       "typed it in the field")
    if action == "choose":
        option = args.get("option")
        if element["kind"] != "choice" or option not in element.get("options", []):
            raise Stop("That isn't one of the choices there.")
        return Settled(reading.session, "choose", {**where, "option": option},
                       f"Choose on {site}\nIn the list the page calls {label}\n\nThe page's choice: \u201c{_line(option, 300)}\u201d",
                       "chose it in the list")
    raise Stop("Harbor can't do that in the browser, so nothing was done.", "Harbor can open, click, type or choose.")


async def _settle_click(reading: Reading, element: dict, where: dict, label: str, site: str) -> Settled:
    if element["kind"] == "link":
        url = await public_address(element.get("url"))
        return Settled(reading.session, "click", where, f"Follow a link on {site}\nThe page calls it {label}\n\nTo: {url}",
                       "followed the link")
    if element["kind"] != "button":
        raise Stop("Only a link or a button can be clicked.")
    if not element["submits"] and not _SENDS.search(label):
        return Settled(reading.session, "click", where, f"Click on {site}\nThe button the page calls {label}",
                       "pressed the button")
    form = element.get("form")
    fields = form.get("fields") if isinstance(form, dict) else None
    if (not isinstance(fields, list) or len(fields) > 200 or not isinstance(form.get("method"), str)
            or not all(isinstance(f, dict) and isinstance(f.get("label"), str) and isinstance(f.get("value"), str)
                       for f in fields)):
        raise Stop("Harbor can't tell what that button would send, or where, so it has to be pressed by hand.")
    to = await public_address(form.get("url"))
    going = "\n".join(f"{_line(f['label'], 120) or '(unnamed)'}: {f['value']}" for f in fields) or "(nothing filled in)"
    if len(going) > 20_000 or any(c != "\n" and c != "\t" and not c.isprintable() for c in going):
        raise Stop("Harbor can't show everything that button would send, so it has to be pressed by hand.")
    return Settled(reading.session, "click", where,
                   f"Submit on {site}\nThe button the page calls {label}\nGoes to: {to}\n\nThe page's fields and what is in them:\n{going}",
                   "pressed the button")


def card(args: dict) -> str | None:
    """What the card shows. Without it the call is refused later."""
    made = _settled(args)
    if made is None:
        return None
    made.shown = True
    return made.card


def _settled(args: dict, take: bool = False) -> Settled | None:
    turn, key = turns._turn.get(), args.get("settled")
    if turn is None or not is_host_bound(key):
        return None
    return turn.settled.pop(key, None) if take else turn.settled.get(key)


async def browser_action(action: str, url: str = "", ref: str = "", text: str = "", option: str = "",
                         settled: str = "") -> str:
    try:
        turns.current()
    except turns.NotAllowed as why:
        return not_done(f"(not done: {why})", question=str(why))
    made = _settled({"settled": settled}, take=True)
    if made is None or not made.shown:
        why = "This needs a card that shows exactly what would be done, so nothing was done."
        return not_done(f"(not done: {why})", question=why)
    try:
        await LINK.ask(made.session, made.do, made.args, ACT_S)
    except LostAnswer:
        return browser_result(UNKNOWN, "unknown", question=UNKNOWN_SAID.format(made.done))
    except (NotConnected, Refused) as why:
        return not_done(f"(not done: {_failed(why)})", question=_failed(why))
    # Not where it led, either: an address is the page's words too. Reading the page says that.
    return browser_result(f"Done in the browser: {made.done}.", "succeeded")


# -- registration ------------------------------------------------------------------------------

def install() -> None:
    """Register both tools. Linux only, so a Mac's tools stay as they are."""
    from service.tools.registry import _NOT_DONE_TOOLS
    from service.tools.short_descriptions import SHORT
    _NOT_DONE_TOOLS["browser_action"] = __name__        # its refusals prove that nothing was done
    register("read_browser_page",
             "Read the web page the user has open in their browser, with its links, buttons and fields. Only sites "
             "they allowed. With no arguments: the tab in front. list_tabs=true lists the tabs to choose from.",
             {"type": "object", "properties": {
                 "tab": {"type": "integer", "minimum": 1, "maximum": 400, "description": "A number from list_tabs."},
                 "list_tabs": {"type": "boolean"},
                 "more": {"type": "boolean", "description": "The next part of the page just read."},
                 "scroll": {"type": "string", "enum": ["up", "down"],
                            "description": "Scroll the page just read, then read it again."}},
              "required": []}, "browser_read",
             ["what does this page say", "summarize the page I'm on", "what's in my open tab", "which tabs are open",
              "read this article in my browser"])(read_browser_page)
    register("browser_action",
             "Act in the user's browser: open an address, or click, type or choose on the page just read with "
             "read_browser_page. The user confirms every action on a card. Read the page again to see what came of it.",
             {"type": "object", "properties": {
                 "action": {"type": "string", "enum": ["open", "click", "type", "choose"]},
                 "url": {"type": "string", "description": "For open."},
                 "ref": {"type": "string", "description": "The ref of the link, button or field."},
                 "text": {"type": "string", "description": "For type: replaces what is in the field."},
                 "option": {"type": "string", "description": "For choose: one of its choices, exactly."}},
              "required": ["action"]}, "browser_action",
             ["click the next button on this page", "fill in this form", "open this link in my browser",
              "type this into the search box"])(browser_action)
    SHORT.update({"read_browser_page": "Read the page open in the user's browser, or list their tabs.",
                  "browser_action": "Open, click, type or choose in the user's browser; always confirmed."})
