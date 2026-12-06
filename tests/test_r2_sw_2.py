"""Source checks for the cloud-consent wiring: what a pure Swift check can't see, because it
is wiring between the app delegate, the Settings loader and the consent store. Reads source
only; no app, service or network."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app/Sources/HarborApp"


def _read(name: str) -> str:
    return (APP / name).read_text()


def _body(text: str, signature: str) -> str:
    """The brace-balanced body that follows `signature`."""
    start = text.index(signature)
    open_at = text.index("{", start)
    depth = 0
    for i in range(open_at, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[open_at:i + 1]
    raise AssertionError(f"unbalanced body after {signature!r}")


def test_a_later_launch_look_never_overwrites_settings_the_page_already_read():
    """The launch question looks again at 3, 9, 21, 45 and 90 s when it couldn't be decided.
    A look after the first refreshes the shared Settings draft (provider, URL, model, roles),
    so a refresh the person did on Settings > Models meanwhile must end the loop instead:
    that page asks about the kinds already on itself when the state becomes known."""
    ask = _body(_read("AppDelegate.swift"), "private func askAboutCloudKindsAlreadyOn()")
    loop = ask[ask.index("for wait in [0] + CloudConsent.lookAgainAfter {"):ask.index("guard known, let self")]
    guard = "if wait > 0, !self.settingsLoader.cloudStateUnknown { return }"
    assert guard in loop
    assert loop.index("cloudSaving") < loop.index(guard) < loop.index("await self.settingsLoader.refreshCloud()")
    # Nothing is counted as asked by that way out.
    assert "cloudConsentChecked = true" not in loop
