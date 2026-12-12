"""Play, pause and skip through MPRIS, the interface every Linux media player offers."""
from __future__ import annotations

import time
from dataclasses import dataclass

from service.linux import bus
from service.linux.bus import BusError
from service.linux.desktop.levels import settle

PREFIX = "org.mpris.MediaPlayer2."
PATH = "/org/mpris/MediaPlayer2"
ROOT = "org.mpris.MediaPlayer2"
PLAYER = "org.mpris.MediaPlayer2.Player"

_ACTIONS = {"play": "play", "resume": "play", "pause": "pause", "stop": "pause",
            "next": "next", "skip": "next", "previous": "previous", "back": "previous"}
_METHODS = {"play": "Play", "pause": "Pause", "next": "Next", "previous": "Previous"}
_RANK = {"Playing": 0, "Paused": 1}


def _clean(text, limit: int = 80) -> str:
    """Text a player wrote is data: one line, no control characters, bounded."""
    plain = "".join(ch if ch.isprintable() else " " for ch in str(text))
    return " ".join(plain.split())[:limit]


@dataclass(frozen=True)
class _Player:
    name: str            # the bus name
    identity: str
    status: str
    title: str
    props: dict

    def can(self, key: str) -> bool:
        return self.props.get(key, True) is not False


def available() -> str:
    """Players come and go, so the tool is offered whenever there is a session bus."""
    try:
        with bus.connect():
            return ""
    except BusError:
        return "Harbor can't reach this session's D-Bus, so it can't control a music or video player."


# All players together get this long, and at most this many are asked: a player that hangs, or
# many of them, must not hold up the answer.
PLAYERS_SECONDS = 4.0
MAX_PLAYERS = 12


def _players(session) -> list[_Player]:
    found = []
    until = time.monotonic() + PLAYERS_SECONDS
    names = sorted(n for n in session.names() if n.startswith(PREFIX))[:MAX_PLAYERS]
    for name in names:
        left = until - time.monotonic()
        if left <= 0.05:
            break
        try:
            props = session.get_all(name, PATH, PLAYER, timeout=min(2.0, left))
        except BusError:
            continue                                   # went away since it was listed, or hangs
        left = until - time.monotonic()
        try:
            identity = session.get(name, PATH, ROOT, "Identity", timeout=min(1.0, left)) if left > 0.05 else ""
        except BusError:
            identity = ""
        meta = props.get("Metadata")
        title = meta.get("xesam:title", "") if isinstance(meta, dict) else ""
        found.append(_Player(name, _clean(identity, 40) or _clean(name[len(PREFIX):], 40),
                             str(props.get("PlaybackStatus", "")), _clean(title), props))
    return found


def _matches(player: _Player, wanted: str) -> bool:
    short = player.name[len(PREFIX):].lower()
    return wanted in (player.identity.lower(), short) or short.startswith(wanted + ".") or \
        player.identity.lower().startswith(wanted)


def _choose(players: list[_Player], wanted: str) -> _Player | None:
    if wanted:
        return next((p for p in players if _matches(p, wanted)), None)
    ranked = sorted(players, key=lambda p: (_RANK.get(p.status, 2), not p.title))
    return ranked[0] if ranked else None


def _status(session, player: _Player) -> str | None:
    try:
        return str(session.get(player.name, PATH, PLAYER, "PlaybackStatus"))
    except BusError:
        return None


def media_control(action: str, player: str = "") -> str:
    key = _ACTIONS.get(str(action or "").strip().lower())
    if key is None:
        return "(error: unknown action. Use play, pause, next or previous.)"
    wanted = _clean(player, 40).lower()
    try:
        with bus.connect() as session:
            players = _players(session)
            chosen = _choose(players, wanted)
            if chosen is None:
                if wanted and players:
                    return (f"(I can't find a player called '{_clean(player, 40)}'. "
                            f"Open now: {', '.join(p.identity for p in players)}.)")
                return "(No music or video player is open.)"
            who = chosen.identity
            if not chosen.can("CanControl"):
                return f"({who} doesn't let other programs control it.)"
            refusal = {"next": ("CanGoNext", f"{who} says there is no next track."),
                       "previous": ("CanGoPrevious", f"{who} says there is no earlier track."),
                       "play": ("CanPlay", f"{who} says it can't play right now."),
                       "pause": ("CanPause", f"{who} says it can't be paused right now.")}[key]
            if not chosen.can(refusal[0]):
                return f"({refusal[1]})"
            try:
                session.call(chosen.name, PATH, PLAYER, _METHODS[key])
            except BusError as exc:
                return f"({who} didn't accept that: {_clean(exc.message, 120).rstrip('.')}.)"
            if key in ("play", "pause"):
                want = "Playing" if key == "play" else "Paused"
                now = settle(lambda: _status(session, chosen), lambda s: s == want)
                if now != want:
                    return (f"(I asked {who} to {key}, but "
                            + ("it didn't confirm that." if now is None else f"it says it is {now.lower()}.") + ")")
                what = f" {chosen.title}" if chosen.title else ""
                return f"{'Playing' if key == 'play' else 'Paused'}{what} on {who}."
            return (f"Skipped to the next track on {who}." if key == "next"
                    else f"Went back to the previous track on {who}.")
    except BusError:
        return "(Harbor can't reach this session's D-Bus, so it can't control a player.)"


def pause_all() -> int:
    """Pause every player that is playing, for the sleep timer. How many were paused."""
    count = 0
    try:
        with bus.connect() as session:
            for player in _players(session):
                if player.status != "Playing" or not player.can("CanPause"):
                    continue
                try:
                    session.call(player.name, PATH, PLAYER, "Pause")
                    count += 1
                except BusError:
                    continue
    except BusError:
        return 0
    return count
