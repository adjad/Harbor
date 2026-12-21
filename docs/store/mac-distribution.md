# Mac distribution: GitHub, notarized

**Verdict: the Mac app cannot go on the Mac App Store as built.** It ships from GitHub. The release
that people download should be signed with a Developer ID certificate and notarized by Apple; today
it is ad-hoc signed and the release notes tell people to remove the quarantine flag (findings
MAS-01, SEC-04, REL-05). Fixing that is the owner's first job.

## Why not the Mac App Store

Every Mac App Store app must run in the App Sandbox. Much of what Harbor does cannot:

| Finding | What cannot run sandboxed |
| --- | --- |
| MAS-07 | The app has no App Sandbox entitlement and no store signing or packaging path. |
| MAS-08 | Reading Mail, Messages and browser history from other apps' private stores, which needs Full Disk Access. |
| MAS-09 | Apple Events to other apps, AppleScript and shell commands the model writes (after approval). |
| MAS-10 | Code downloaded and run after install: the Google tools helper (workspace-mcp, fetched from PyPI by uv), user skills with scripts and user MCP servers. |
| MAS-11 | The encrypted vault (`hdiutil`), `tccutil reset`, moving itself to Applications, `/bin/sh` relaunch, `lsof`, and the iPhone gateway's use of the `tailscale` command. |
| MAS-V01 | Reading other apps through the Accessibility API (browser pages, Canvas for Study, and, in a build with WhatsApp turned on, sending in WhatsApp and reading WhatsApp's database). |
| LIC-01 | The bundled engine contains GPL-3.0 and LGPL packages (mlx-embeddings among them); GPL terms conflict with the App Store's terms. |
| MAS-14 | Several gigabytes of model weights downloaded after install, and no on-device model below macOS 26.2 although the app allows macOS 14. |

## What a store edition would take (MAS-13, option B)

Only if the owner decides a reduced "Harbor for the App Store" is worth it:

- a separate build command with store entitlements (sandbox, network client and server for the
  local service, user-selected files, calendars, contacts, microphone), sandbox and inherit on every
  nested binary, a provisioning profile, Apple Distribution signing and a signed installer package;
- a compile-time and run-time store flag that removes Mail and Messages reading, browser history,
  scripting and shell, Accessibility reading, WhatsApp, skills with scripts, MCP servers, the vault,
  the iPhone gateway and any updater;
- Google through its APIs only, with the helper bundled and signed, or replaced by Harbor's own code;
- the engine without GPL packages, or no bundled engine;
- macOS 26.2 or later;
- its own privacy manifest, App Privacy answers ([app-privacy.md](app-privacy.md)), age rating
  ([age-rating.md](age-rating.md)) and encryption answer with the French decision
  ([export-compliance.md](export-compliance.md));
- detailed review notes, with a real chance of rejection over the model download.

What would be left: Calendar, Reminders, Contacts, Google mail, calendar, Drive and Tasks, Ask,
Ideate, voice and meeting notes. Brief and mail triage on Apple Mail would be GitHub-only.

**Recommendation: option A, GitHub only, notarized.**

**WhatsApp is not in the GitHub release either.** The owner decided on 2026-12-05 to leave it out of
release builds: Harbor's WhatsApp connection reads WhatsApp's local store and presses Return in
the WhatsApp app to send, and the project could not show that this keeps within WhatsApp's Terms
of Service, whose "Acceptable Use Of Our Services" section bars "auto-messaging" (the project's
reading, not legal advice). Every packaged build has it off; `harbor-build preview
--with-whatsapp` turns it on for a local preview, and the release commands refuse the flag. A
builder who turns it on does so against that reading and at the risk of their own WhatsApp
account. See [docs/platforms.md](../platforms.md#build-switch). A store edition would leave it out
regardless (guideline 5.2.2).

## Developer ID: the steps

The signed and notarized path already exists in `.github/workflows/harbor-build.yml` (the
"Approved signed release" job) and `build-support/release.py`. It has never run, because the
credentials do not exist.

1. **Enrol in the Apple Developer Program** (paid; individual or organisation). The team name
   appears in Gatekeeper dialogs.
2. **Create a "Developer ID Application" certificate** in Certificates, Identifiers & Profiles.
   Export it with its private key as a `.p12` file with a strong password. Keep the file out of the
   repository (`.gitignore` already ignores `*.p12`-style signing material).
3. **Create an App Store Connect API key** with the Developer role (Users and Access ›
   Integrations). Download the `.p8` file once; note the key id and issuer id.
4. **Create the GitHub environments** `release` and `release-ad-hoc` (Settings › Environments) with
   the owner as required reviewer. The workflow fails closed without them.
5. **Add six secrets to the `release` environment** (not to the repository):

   | Secret | Value |
   | --- | --- |
   | `HARBOR_SIGNING_P12_BASE64` | the `.p12` file, base64-encoded |
   | `HARBOR_SIGNING_P12_PASSWORD` | its password |
   | `HARBOR_SIGNING_IDENTITY` | the certificate's name, `Developer ID Application: <name> (<team id>)` |
   | `HARBOR_APPLE_API_KEY_BASE64` | the `.p8` file, base64-encoded |
   | `HARBOR_APPLE_KEY_ID` | the key id |
   | `HARBOR_APPLE_ISSUER_ID` | the issuer id |

6. **Dry-run on a test tag first.** Check that every nested binary (the bundled Python, the engine,
   the helpers) signs under the hardened runtime with its entitlements, and that notarization and
   stapling succeed. Then download the result on a second Mac and open it with no warning.
7. **Publish with `publish: true`.** Stop using `publish_ad_hoc` for public releases, or label those
   builds as for developers only. Once releases are notarized, the build-support owner removes the
   `xattr` step from the first-launch note in `build-support/release.py`.
8. **Expect one-time re-prompts.** Moving from ad-hoc to Developer ID signing changes the app's code
   identity, so macOS asks again for the permissions people granted before. Say so in that release's
   notes.

## Decisions that go with it

- **Bundle identifier (MAS-17, REL-11, LIC-12).** The Mac app is `com.harbor.assistant`, the iPhone
  app `app.harbor.iphone`. Apple does not require owning the domain, but the id must not already be
  registered by someone else, and generic ids often are. Register both in Certificates, Identifiers
  & Profiles before the first Developer ID build; if either is taken or the owner wants one prefix,
  change it together with that first build (permissions are re-asked then anyway) and migrate
  Keychain item names.
- **Updates (MAS-16).** The GitHub app has no updater. Options: Sparkle 2 with an EdDSA-signed
  appcast on GitHub, never installing without consent; or an opt-in "new version available" check
  against the GitHub releases page. Either is a new network call, so it must be off until the person
  turns it on, and listed in [PRIVACY.md](../../PRIVACY.md).
- **Immutable releases (GAP-14).** After the first notarized release, turn on release immutability
  in the repository settings, so tags and assets cannot be replaced.
- **iCloud Private DB away-from-home phone relay (optional signed-build opt-in).** Local dev, CI,
  and ad-hoc builds continue to sign with `build-support/app.entitlements` (no CloudKit entitlement),
  and `PhoneICloudRelay` inspects the binary's signed entitlements before ever touching `CKContainer`,
  staying cleanly dormant while local Wi-Fi Pinned TLS pairing works normally. Once Developer ID
  (with a macOS CloudKit provisioning profile) or App Store signing is enabled for
  `iCloud.com.harbor.assistant`, sign the Mac app with `build-support/app-icloud.entitlements` and
  the iOS companion with `ios/App/HarborPhone-iCloud.entitlements` to enable zero-knowledge
  AES-256-GCM away-from-home cellular failover via the user's Private CloudKit database.
