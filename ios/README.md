# Harbor for iPhone

A SwiftUI iPhone app for Harbor with three places to run, switchable from the
chat's title bar:

| Mode | Where turns run | What it can do |
| --- | --- | --- |
| **Mac** | Harbor on your Mac, through the phone gateway over Tailscale | Everything Harbor does on the Mac: mail, messages, calendar, reminders, tools, with approval cards for actions |
| **iPhone** | Gemma 4 E2B (8 GB iPhones) or Ling-3.0-tiny (12 GB iPhones) on the phone with MLX | Private chat with no network. No tools. |
| **Cloud** | Any OpenAI-compatible provider, with your own API key | Chat with a larger model. No tools. |

A conversation belongs to one mode (a Mac chat's history lives on the Mac), so
switching modes mid-chat starts a new chat.

On a fresh install Harbor asks where it should run, with one line on what each mode
needs, and suggests iPhone mode on phones that can run Gemma (8 GB) and Cloud otherwise.
It never starts in Mac mode with no Mac paired.

App Store readiness (what's done and what the owner still has to do):
[docs/app-store.md](docs/app-store.md). Export compliance: [docs/export-compliance.md](docs/export-compliance.md).

## Layout

- `App/`: SwiftUI app (chat, settings, pairing scanner, engines, on-device model copy).
- `Sources/HarborPhoneKit/`: platform-neutral logic, unit-tested on the Mac:
  SSE and OpenAI stream decoding, `<think>` filtering, pairing links, gateway and cloud
  clients, conversation storage, phone system prompt.
- `Packages/HarborLing/`: Ling's `bailing_hybrid` architecture ported to MLX Swift, plus
  a parity tool against the Python reference, and `GemmaRuntime`, which runs Gemma 4 through
  mlx-swift-lm's own `Gemma4Model` (text weights only). See its README.
- `Sources/HarborCore/`, `Sources/WorkflowContractRunner/`: the earlier workflow20 contract
  foundation, built by `Package.swift` for its tests and runner only; the app doesn't compile it.
- `App/Assets.xcassets` (icon and accent colour), `App/PrivacyInfo.xcprivacy` (privacy manifest)
  and `App/Acknowledgements.json` (open-source licences shown in Settings → Acknowledgements) are
  the app's bundled resources. `scripts/make_ios_icon.swift` draws the icon;
  `scripts/generate_acknowledgements.py` rebuilds the licence list from the resolved packages.
- `../service/phone_gateway/`: the Mac side. Protocol: [docs/PHONE_GATEWAY.md](docs/PHONE_GATEWAY.md).

## Set up the Mac side

There is no pairing screen in the Mac app yet, so Mac mode takes the command-line steps below
(Settings → Mac on the iPhone links here).

1. Install Tailscale on the Mac and the iPhone and sign both in to the same tailnet.
2. In the Harbor project folder on the Mac:

   ```sh
   .venv/bin/python -m service.phone_gateway pair --name "My iPhone"
   ```

   Scan the QR code with the iPhone's Camera (it opens Harbor, and asks before pairing, even
   on the first-run screen) or from Settings → Mac.
3. Keep the gateway running while you use Mac mode (`--model` also offers a model folder to the phone, Ling or Gemma 4 E2B):

   ```sh
   .venv/bin/python -m service.phone_gateway serve --model /path/to/a-ling-or-gemma-4-model-folder
   ```

The gateway binds only the Mac's Tailscale address, needs a paired token for
everything except `ping`, forwards a fixed set of routes to the backend on
`127.0.0.1:8765`, and never exposes the backend itself. `devices` lists paired
phones; `revoke <id>` removes one.

## Build and run

```sh
python3 ios/scripts/generate_project.py          # after adding/removing Swift files or resources
open ios/HarborPhone.xcodeproj
```

The generator also writes `HarborPhone.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved`
from `Packages/HarborLing/Package.resolved`, so Xcode builds and archives use the tested package
versions instead of resolving newer ones.

To run on your iPhone, create `ios/Config/Local.xcconfig` (git-ignored):

```
DEVELOPMENT_TEAM = ABCDE12345
HARBOR_BUNDLE_ID = com.yourname.harbor
```

A free Apple ID "Personal Team" works for installing on your own phone. On-device models need
the *Increased Memory Limit* entitlement (`App/HarborPhone.entitlements`). If your
team can't sign it, remove that key; Mac and Cloud modes don't need it.

The Simulator runs Mac and Cloud modes. MLX needs a real GPU, so iPhone mode only
works on a device. Simulator builds also accept a `127.0.0.1` pairing link, which
reaches a gateway started with `serve --host 127.0.0.1`. Sign Simulator builds you
run, even ad hoc (`CODE_SIGN_IDENTITY=- CODE_SIGN_STYLE=Manual DEVELOPMENT_TEAM=`):
an unsigned app has no Keychain access, so saving a pairing or key fails with -34018.

## On-device models

Settings → iPhone lists the models on the phone and which one is in use. Each folder's
`config.json` `model_type` picks the runtime (`gemma4` → `GemmaRuntime`, `bailing_hybrid` →
`LingRuntime`); only one is loaded at a time.

- **Gemma 4 E2B** (`Jundot/gemma-4-E2B-it-oQ4e-mtp`, a 4-bit build of Google's Gemma 4 E2B under the
  [Gemma 4 licence, Apache 2.0](https://gemma.ai/resources/apache-2/); recommended below ~10 GB of RAM): downloaded
  from Hugging Face over HTTPS at a pinned commit (`PinnedModel.gemma4E2B` in
  `Sources/HarborPhoneKit/OnDeviceModels.swift`, the one place the file list, sizes and SHA-256s
  live), or copied from the Mac (a larger Gemma 4, such as E4B, shares the `gemma4` type and is
  refused before anything is copied). About 3.8 GB on disk; `model-mtp.safetensors` and
  `processor_config.json` are never fetched. Loads only with about 4 GB free
  (`OnDeviceMemory` has the arithmetic). Chat runs with thinking off, temperature 0.8,
  top-p 0.95, top-k 64.
- **Ling 3.0 tiny** (12 GB iPhones): copied from the Mac. Needs about 5.8 GB free.

Both paths check every file's size and SHA-256 before it counts, write the same
`harbor-verified.json` receipt and keep the folder out of iCloud backup. A connection that drops
mid-file is retried a few times from where it stopped. A download that is stopped (Cancel, no
Wi-Fi, Harbor closed) keeps the files it finished, so downloading again fetches only the rest;
the file it was on starts over. Settings lists such a folder so it can be deleted instead.

## Tests

```sh
swift test --package-path ios                                         # HarborPhoneKit + HarborCore
.venv/bin/python -m pytest tests/test_phone_gateway.py -q             # Mac gateway
xcodebuild -project ios/HarborPhone.xcodeproj -scheme HarborPhone -sdk iphonesimulator \
  -destination 'generic/platform=iOS Simulator' CODE_SIGNING_ALLOWED=NO build
```

## Privacy

- **iPhone mode**: nothing leaves the phone.
- **Mac mode**: traffic stays inside your tailnet (WireGuard-encrypted). The pairing
  token is in the iPhone Keychain (this device only); the Mac stores only its SHA-256.
  The Mac answers with whatever model it is set to use, which may be a cloud model.
- **Cloud mode**: prompts and recent chat history go to the provider you chose. The
  privacy line and the mode menu name its host, and Harbor asks once per host before the
  first Cloud chat is sent there; for OpenRouter and OpenAI the question links the provider's
  privacy policy. Settings → Cloud lists the allowed hosts with a "Stop sending Cloud chats
  to …" button that takes the yes back (and leaves Cloud mode if chats were going there).
  With OpenRouter, every request carries `provider: {"data_collection": "deny"}`, so it is
  routed only to providers that don't store or train on it; if none serves the model,
  OpenRouter doesn't pass it to any model provider and Harbor says so. The API key is in the
  iPhone Keychain (this device only). Cloud mode has no tools and no access to mail, calendar
  or files.
- **Every mode**: chats are saved on the iPhone (`Application Support/Harbor/conversations.json`,
  file protection on) and that folder is excluded from iCloud and computer backups. If iOS
  refuses that, chats are still saved, Settings doesn't claim they're left out of backups, and
  the next launch tries again. Swipe a chat to delete it from the iPhone; deleting the app
  deletes them all. Mac-mode chats are also kept by Harbor on the Mac.
- Model files copied from the Mac are checked against the Mac's SHA-256 before use,
  are excluded from iCloud backup, and contain no executable code (`.py` is never served).
- Downloading Gemma from Hugging Face is a plain HTTPS file download (no account, no token);
  Hugging Face sees the phone's IP address and the files requested, nothing else. Each file
  must match the size and SHA-256 pinned in the app.

## Shared workflow20 contract

The earlier foundation's contract runner is unchanged; see
[CAPABILITIES.md](docs/CAPABILITIES.md):

```sh
swift run --package-path ios workflow20-ios /path/to/cases/actions.json
```
