# Homebrew install and the signed release steps

## Installing with Homebrew

Harbor's cask lives in this repository (`Casks/harbor.rb`), so tap the repository
once, then install:

```bash
brew tap adjad/harbor https://github.com/adjad/Harbor
brew install --cask harbor
```

The cask installs the notarized app ZIP from GitHub Releases, checks its SHA-256,
and needs an Apple silicon Mac on macOS 14 (Sonoma) or later. `brew upgrade --cask harbor`
moves to a newer release once its cask is committed. `brew uninstall --cask harbor`
removes the app; `brew uninstall --zap --cask harbor` also removes Harbor's app folders
(`~/Library/Application Support/Harbor`, its caches, cookies, settings and saved window
state). It does **not** remove `~/.moe`, where Harbor keeps chats, memory and mail copies:
use Harbor's Reset (`/resetharbor`) first, or delete that folder yourself.

The cask is only filled for a **Developer ID signed and notarized** release. Ad-hoc
releases (`publish_ad_hoc`) are not offered through Homebrew: macOS would block them
on first launch. Until the first notarized release, the checked-in cask still holds its
placeholders and `brew install` refuses it.

## What the signed release job does

A manual dispatch of **Harbor build** on a `v<version>` tag with **Sign, notarize and
publish** runs the `release` job in the protected `release` environment. After its
host and reviewer checks it looks at which secrets are set (only whether each is set,
never its value):

- If any of the six Developer ID / notarization secrets is missing, the job **fails**
  with an error naming the missing secrets (never their values) and skips every later
  step, so nothing is signed or published and the run cannot pass for a release. Builds
  on pull requests, `main` and tags never read these secrets.
- With all six, it rebuilds the tag, signs with the Developer ID certificate,
  submits with `xcrun notarytool submit --wait`, staples with `xcrun stapler staple`,
  verifies and publishes (`build-support/release.py`), attests the ZIP, then:
  - **Sparkle appcast**: when `HARBOR_SPARKLE_EDDSA_KEY` is also set,
    `build-support/sparkle_appcast.py --sign-update auto` signs the ZIP with Sparkle's
    `sign_update` (the copy SwiftPM unpacks with Sparkle.framework; the key goes to its
    stdin, never to a file or argument) or with the script's built-in Ed25519 signer when
    that tool is not there, when the key is a 64-byte keypair or a PKCS#8 PEM rather than
    the 32-byte seed `generate_keys -x` writes, or when `sign_update` fails. It checks the signature against the key's public half, then
    uploads `appcast.xml` to the release, where the app's feed URL
    (`releases/latest/download/appcast.xml`) finds it. Without the key the step says so
    and skips.
  - **Homebrew cask**: `build-support/homebrew_cask.py` fills `Casks/harbor.rb` with the
    version, build number and the notarized ZIP's SHA-256. The filled cask is shown in
    the job summary and kept with the release receipts; it is not published.

## Secrets the signed path needs

Set these in the `release` environment (repository Settings > Environments). None is
in the repository, and the workflow never prints them.

| Secret | What it is |
| --- | --- |
| `HARBOR_SIGNING_P12_BASE64` | Developer ID Application certificate and private key, `.p12`, base64 |
| `HARBOR_SIGNING_P12_PASSWORD` | Password of that `.p12` |
| `HARBOR_SIGNING_IDENTITY` | The identity name, starting `Developer ID Application:` |
| `HARBOR_APPLE_API_KEY_BASE64` | App Store Connect API key (`.p8`) for `notarytool`, base64 |
| `HARBOR_APPLE_KEY_ID` | That API key's ID |
| `HARBOR_APPLE_ISSUER_ID` | The API key's issuer ID |
| `HARBOR_SPARKLE_EDDSA_KEY` | Optional. Sparkle EdDSA private key (`generate_keys -x` output); without it no appcast is made |

The app checks updates against `SUPublicEDKey`, which the build takes from
`HARBOR_SPARKLE_PUBLIC_ED_KEY` (`build-support/pipeline.py`); it must be the public half
of `HARBOR_SPARKLE_EDDSA_KEY`.

## Release steps

1. Push the `v<version>` tag and let **Full verified artifact** pass.
2. Dispatch **Harbor build** on that tag with **Sign, notarize and publish** checked and
   approve the `release` environment.
3. Check the job summary: the job passed, the appcast step uploaded
   `appcast.xml`, and the filled cask is shown.
4. Open a pull request that replaces `Casks/harbor.rb` with the filled cask from the
   summary (or the `harbor-release-receipts-<sha>` artifact). Once merged,
   `brew install --cask harbor` installs that release.

To sign an appcast by hand on a maintainer Mac whose login Keychain holds the Sparkle key
(`generate_keys` stores it there), run without any key in the environment:

```bash
python3 build-support/sparkle_appcast.py --sign-update auto --keychain --archive <zip> --version <version> --build-number <build> --download-url <https url> --output appcast.xml
```
