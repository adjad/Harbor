# App Privacy answers

App Store Connect › the app › App Privacy. These answers follow from [PRIVACY.md](../../PRIVACY.md)
and must stay consistent with it and with the app's privacy manifest. Re-check them whenever a
change adds a network destination, an SDK, analytics or crash reporting.

## How Apple defines "collect"

Apple counts data as collected when it is sent off the device in a way that lets the developer or
the developer's third-party partners (for example analytics, advertising or SDK providers whose
code is in the app) access it for longer than it takes to serve the request in real time. Data
processed only on the device is not collected.

## Harbor for iPhone

**Answer: Data Not Collected.** **Tracking: No.**

Why, checked against `ios/` on `main` after `fb0b938`:

- The app has no account, no analytics, no advertising, no crash reporting and no server run by the
  developer (Adi Jain). Its packages are MLX, Hugging Face's Swift packages, Jinja, yyjson, EventSource and
  Apple's own packages; none is an analytics, advertising or tracking SDK
  (`ios/App/Acknowledgements.json`).
- **iPhone mode:** the model runs on the phone. Nothing leaves it except the one-time model
  download from Hugging Face, which sees the IP address and the files requested, as any download
  does. The developer receives nothing from it.
- **Mac mode:** messages go to the person's own Mac over their own Tailscale network. That Mac is
  theirs, not the developer's.
- **Cloud mode:** messages go straight from the phone to the provider the person chose, with the
  person's own API key and under the person's own account (OpenRouter, OpenAI or any
  OpenAI-compatible service). The app calls the provider's public API over HTTPS with no provider
  SDK, so the provider is the person's service, not the developer's partner. The app names the
  provider and asks before the first message goes to it.
- Chats are kept on the phone and left out of backups. The Keychain holds the key and the pairing.
- `ios/App/PrivacyInfo.xcprivacy` declares `NSPrivacyTracking` false, no tracking domains and no
  collected data types, plus the required-reason APIs the app and its packages use.

**If the owner prefers a more conservative label**, the defensible alternative is: User Content ›
Other User Content, used for App Functionality, not linked to the user, not used for tracking. It is
not required by the reasoning above, and it would then have to be added to the privacy manifest
too, so the two match. Pick one and keep it.

## A Mac app (only if a Mac App Store build is ever made)

**Answer: Data Not Collected.** **Tracking: No.**

The same reasoning applies: Harbor's service runs on the Mac and the developer runs no server.
Everything that leaves the Mac goes to a service the person chose and, where an account is needed,
under the person's own account: web lookups to public services (DuckDuckGo, Wikipedia, OpenAlex,
Google News, Open-Meteo, wttr.in, the US National Weather Service, OpenStreetMap services, Yahoo
Finance, ipify, the Internet Archive), model downloads from Hugging Face, a cloud model with the
person's key, Google with the person's sign-in, and Slack and Discord if the person connects them.
None of these is an SDK the developer added. WhatsApp is not in release builds (its connection
cannot be shown to keep within WhatsApp's terms; see [docs/platforms.md](../platforms.md#build-switch)),
and Apple's guideline 5.2.2 would keep it out of any store build anyway.

Two cautions for a Mac App Store build:

- **Google sign-in.** If the build includes the built-in Google sign-in client, Google treats the
  developer's Google Cloud project as the app the person grants access to. The data still goes from
  Google to the Mac only, so it is not collected by the developer, but the build would then need
  Google's verification first (see [google-oauth-verification.md](google-oauth-verification.md)).
  Once a Google account is linked, the "Learn from my use" log keeps no content, only a count line per exchange, within the limits listed in [PRIVACY.md](../../PRIVACY.md#learn-from-my-use).
- **A Mac App Store build also needs its own privacy manifest** (`PrivacyInfo.xcprivacy` in the app
  bundle and in each bundled framework that uses a required-reason API). `build-support/pipeline.py`
  does not write one today, because the GitHub build does not need it.

## Age

Harbor is for people 18 and over (decided 2026-12-05; [age-rating.md](age-rating.md)). The app asks
no age and keeps none, so the age decision adds nothing to the data answers above.

## Privacy policy URL

<https://github.com/adjad/Harbor/blob/main/PRIVACY.md>. The same URL goes on Google's OAuth consent
screen.
