# Harbor for iPhone on the App Store

What the repository already does for a submission, what only the owner can do, and how to
archive and upload. The public pages the app links to:

- Privacy policy: https://github.com/adjad/Harbor/blob/main/PRIVACY.md
- Terms of use: https://github.com/adjad/Harbor/blob/main/TERMS.md
- Support: https://github.com/adjad/Harbor/blob/main/SUPPORT.md
- Report a problem: https://github.com/adjad/Harbor/issues/new/choose
- Third-party notices: https://github.com/adjad/Harbor/blob/main/THIRD_PARTY_NOTICES.md
- Source: https://github.com/adjad/Harbor

## Done in the repository

- **App icon and accent colour**: `App/Assets.xcassets`, a single 1024 × 1024 opaque icon drawn
  by `scripts/make_ios_icon.swift` from the same "Daybreak" mark as the Mac app. Wired through
  `scripts/generate_project.py` (`ASSETCATALOG_COMPILER_APPICON_NAME = AppIcon`).
- **Privacy manifest**: `App/PrivacyInfo.xcprivacy`. No tracking, no tracking domains, no
  collected data types (Harbor has no account, analytics, ads or crash reporting; what a
  person sends to their own Mac or their own cloud provider isn't collected by Harbor).
  Required-reason APIs, for the app and the packages it links:

  | Category | Reason | Where |
  | --- | --- | --- |
  | User defaults | CA92.1 | Engine choice, cloud settings, pairing fields, model choice, cloud permission per host |
  | Disk space | E174.1 | Free-space check before a model download (`OnDeviceModel.install`); mlx-swift-lm's checkpoint preparation |
  | File timestamp | C617.1 | Model file sizes and dates inside the app container (Harbor, mlx-swift-lm, swift-huggingface) |
  | System boot time | 35F9.1 | MLX's bundled metal-cpp registers `systemUptime`; timing inside the app only |

  Confirm after archiving with Xcode → Organizer → the archive → **Generate Privacy Report**, and
  add any category it lists that isn't here.
- **Export compliance**: `ITSAppUsesNonExemptEncryption = NO`. Reasoning in
  [export-compliance.md](export-compliance.md).
- **No unused permissions**: the Calendar, Reminders and Contacts purpose strings and the dead
  code behind them are gone. The only purpose string left is the camera, used to scan the
  pairing code.
- **First launch**: a short screen explains the three modes and suggests one this iPhone can
  use (iPhone mode on 8 GB phones, otherwise Cloud). The readiness line in the chat opens
  Settings, so there is no dead end. Opening a pairing link (the Mac's code scanned with Camera)
  ends this screen in Mac mode and then asks before pairing.
- **Consent before cloud**: the privacy line and the mode menu name the cloud host. The first
  Cloud chat to a host asks first, naming the host and, for OpenRouter and OpenAI, linking the
  provider's privacy policy; the yes is kept per host and asked again when the host changes.
  Settings → Cloud has "Stop sending Cloud chats to …" for each allowed host, which takes the
  yes back and leaves Cloud mode if chats were going there. OpenRouter requests carry
  `provider: {"data_collection": "deny"}`.
  The Mac-mode line and the pairing prompt say the Mac may use a cloud model.
- **About** in Settings: version and build, Privacy policy, Terms of use, Get help, Report a
  problem (opens GitHub's issue chooser; nothing is sent by the app), Acknowledgements.
- **Acknowledgements**: every open-source package linked into the app, with its full licence and
  notice text, built by `scripts/generate_acknowledgements.py` from the resolved checkouts, plus
  the MIT notice for the Ling model code ported from mlx-lm. The Gemma 4 licence (Apache 2.0) is
  linked there and next to the download button.
- **Report this reply**: the ••• under each answer offers Copy reply and Report this reply.
- **Accuracy note**: the empty chat says "Harbor can be wrong. Check anything important."
- **Chats saved on the phone, out of backups**: the conversation folder is excluded from iCloud
  and computer backups, and Settings says so (and says less if iOS refused). Mac-mode chats are
  also kept by Harbor on the Mac, and Settings says that too.
- **Confirmations** before Unpair, Remove key and Delete model (with the size).
- **Model download**: Settings → iPhone names the Hugging Face repository and size before the
  download, links its page and licence, and keeps the screen awake while it runs.
- **Pinned packages**: the generator writes the project's `Package.resolved` from
  `Packages/HarborLing/Package.resolved`.

## App Transport Security

`App/Info.plist` allows plain HTTP to `*.ts.net` and keeps `NSAllowsLocalNetworking`. Suggested
review-notes paragraph:

> Mac mode talks to Harbor on the user's own Mac over Tailscale, which the user installs and
> signs in to separately. Traffic travels inside Tailscale's WireGuard tunnel. The app accepts a
> pairing only for a `*.ts.net` MagicDNS name or a Tailscale `100.64.0.0/10` address, shows the
> address and asks before pairing, and sends its token only after the Mac proves (HMAC-SHA256)
> that it holds the same pairing. Tailnet names differ per user, so the exception covers
> `ts.net`; `NSAllowsLocalNetworking` is needed because iOS 17 refuses plain-IP connections
> otherwise, and the 100.x address is the fallback when MagicDNS is off. A custom cloud URL may
> use plain HTTP only to a `*.ts.net` name; every other cloud URL must be HTTPS.

## Still to do by the owner

1. **Paid Apple Developer Program membership** and an **App ID** for the bundle ID set in
   `Config/Local.xcconfig` (`HARBOR_BUNDLE_ID`), with the **Increased Memory Limit** capability
   enabled. iPhone mode can't load Gemma without it.
2. **Test on-device Gemma on a real 8 GB iPhone** (iPhone 15 Pro or later): download, load,
   chat, lock the phone mid-download, delete. The memory gate is arithmetic, not a measurement.
3. **App Store Connect record**: name, subtitle, description that matches what the app does,
   category, Privacy policy URL and Support URL (above), age rating questionnaire (the app runs
   open-ended AI chat, including models the user points it at; answer accordingly).
4. **App Privacy answers**: use the prepared answers in `docs/store/` at the repository root.
   In short: Data Not Collected by the developer.
5. **Screenshots** for 6.9" and 6.5" iPhones (iPhone mode and Cloud mode; Mac mode only if it
   ships with a demo path).
6. **Review notes**: a spend-capped OpenRouter key so the reviewer can try Cloud mode; say that
   iPhone mode needs an 8 GB device and a Wi-Fi download of about 3.8 GB of model weights only (no code);
   attach a short video of Mac mode, since pairing needs a Mac with Harbor and a command-line
   step; include the App Transport Security paragraph above.
7. **Decide on Mac mode for the store build.** Pairing still needs a command-line step on the
   Mac (there is no pairing screen in the Mac app). The app says so and links the guide; the
   alternative is to ship a Mac pairing screen first.
8. **Mirror the model**: the Gemma download comes from a third party's Hugging Face repository
   (`Jundot/gemma-4-E2B-it-oQ4e-mtp`, pinned to a commit and checked by SHA-256). If that
   repository disappears, iPhone mode breaks. Mirror it under an account you control and update
   `PinnedModel.gemma4E2B` (repository and commit; the hashes stay the same).
9. **Re-run the generators after package bumps**: `scripts/generate_project.py` and
   `scripts/generate_acknowledgements.py --checkouts <DerivedData>/SourcePackages/checkouts`.
   The current `App/Acknowledgements.json` took licence texts from checkouts a few patch versions
   newer than the pins for some packages; regenerate it against the pinned checkouts before the
   first submission.

## Archive and upload

```sh
python3 ios/scripts/generate_project.py
# Signing: ios/Config/Local.xcconfig (git-ignored) with DEVELOPMENT_TEAM and HARBOR_BUNDLE_ID.
xcodebuild -project ios/HarborPhone.xcodeproj -scheme HarborPhone -configuration Release \
  -destination 'generic/platform=iOS' -archivePath build/HarborPhone.xcarchive \
  -disableAutomaticPackageResolution archive
```

Then open the archive in Xcode → Organizer: **Generate Privacy Report**, **Validate App**, and
**Distribute App → App Store Connect → Upload**. Bump `CURRENT_PROJECT_VERSION` (and
`MARKETING_VERSION` for a new release) in `scripts/generate_project.py` and regenerate before each
upload; App Store Connect refuses a build number it has seen.
