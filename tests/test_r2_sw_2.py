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
    so when the state was read meanwhile (Settings opened on any section, Refresh models) the
    loop skips only the re-read and still goes on to ask: it must not return, or the question
    would never be asked and kinds turned on with no yes would keep sending."""
    ask = _body(_read("AppDelegate.swift"), "private func askAboutCloudKindsAlreadyOn()")
    loop = ask[ask.index("for wait in [0] + CloudConsent.lookAgainAfter {"):ask.index("guard known, let self")]
    guard = "if wait > 0, !self.settingsLoader.cloudStateUnknown { known = true; break }"
    assert guard in loop
    assert loop.index("cloudSaving") < loop.index(guard) < loop.index("await self.settingsLoader.refreshCloud()")
    assert "cloudStateUnknown { return }" not in loop
    # Nothing is counted as asked by that way out: the question below still runs.
    assert "cloudConsentChecked = true" not in loop


def test_the_consent_key_does_not_depend_on_the_chip_the_loader_guesses_back():
    """The yes is stored under providerKey(preset:baseURL:), but the service saves only the
    provider kind and base URL, so SettingsLoader.refreshCloud guesses the chip again: the
    OpenAI-compatible chip at api.openai.com comes back as "openai", the OpenAI chip with an
    edited host as "custom". A key made from the chip then changes at the next refresh and the
    kinds the person agreed to are asked about as if never answered."""
    consent = _read("NotchSettings/CloudConsent.swift")
    key = _body(consent, "static func providerKey(preset: String, baseURL: String) -> String")
    assert "preset +" not in key and "providerKind(" in key
    kind = _body(consent, "private static func providerKind(")
    # Only what the service tells apart: OpenRouter, the Gemini API (or Google's own host,
    # as refreshCloud reads it) and any other OpenAI-compatible endpoint.
    assert '"openrouter"' in kind and '"gemini"' in kind and '"openai-compatible"' in kind
    assert '"openai"' not in kind.replace('"openai-compatible"', "") and '"custom"' not in kind
    assert "generativelanguage.googleapis.com" in kind
    # A yes recorded under a chip's key before this still counts for the same host.
    given = _body(consent, "static func given(")
    assert "legacyKeys(" in given
    legacy = _body(consent, "private static func legacyKeys(")
    assert '"openai|' in legacy and '"custom|' in legacy
    # The loader still reads the chip back from the saved provider and URL, as the key now allows.
    refresh = _body(_read("SettingsLoader.swift"), "func refreshCloud() async")
    assert 'cloudBaseURL == "https://api.openai.com"' in refresh and 'cloudPreset = "custom"' in refresh
    # Both callers hand it the chip and URL they have, so neither needs another key.
    assert "CloudConsent.providerKey(preset: settings.cloudPreset, baseURL: baseURL)" in _read("AppDelegate.swift")
    assert "CloudConsent.providerKey(preset: settings.cloudPreset, baseURL: settings.cloudBaseURL)" in \
        _read("NotchSettings/NotchSettingsModelConnections.swift")
