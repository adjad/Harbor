# Export compliance: Harbor for iPhone

`App/Info.plist` sets `ITSAppUsesNonExemptEncryption` to `NO`, so App Store Connect doesn't ask
the encryption questions for every build. This page records why, so the next reviewer doesn't
need an archive and an `nm` run to check it.

## What the app uses

- **HTTPS through iOS** (`URLSession`): cloud providers the person sets up, and the Hugging Face
  model download. Apple's own guidance names OS-provided HTTPS as exempt.
- **CryptoKit SHA-256 and HMAC-SHA256** for integrity and authentication only: checking each
  downloaded model file against a pinned hash, and the pairing ping proof (the Mac proves it
  holds the pairing token before the phone sends it). Nothing is encrypted with them.
- **Keychain** (`kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`) for the pairing token and
  the cloud API key. This is iOS's own storage.
- **Plain HTTP to the paired Mac, inside Tailscale.** The link is encrypted by Tailscale
  (WireGuard), a separate product the person installs and runs themselves. Harbor doesn't
  bundle or implement it, so it adds no Harbor-implemented encryption. See
  [app-store.md](app-store.md#app-transport-security) for the App Review justification.

## Third-party packages

The app links one local package, `Packages/HarborLing`, which pulls in MLX, mlx-swift-lm and
swift-transformers. Through swift-transformers' `Hub` target it also links swift-huggingface and
swift-crypto, but only swift-crypto's `Crypto` product:

- swift-crypto 4.5.2's `Package.swift` attaches BoringSSL (`CCryptoBoringSSL`) to the `Crypto`
  target only on non-Apple platforms. On iOS, `Crypto` re-exports Apple's CryptoKit.
- `CryptoExtras` / `_CryptoExtras`, the products that link BoringSSL everywhere, are imported by
  nothing in Harbor, swift-transformers or swift-huggingface 1.0.x (they use `import Crypto` only).
- swift-asn1 is resolved but only `CryptoExtras` uses it, so it isn't linked.

## Re-check when

- swift-crypto, swift-huggingface or swift-transformers changes version
  (`Packages/HarborLing/Package.resolved`, and the project pins written by
  `scripts/generate_project.py`);
- any code starts importing `CryptoExtras`, `_CryptoExtras` or `CCryptoBoringSSL`;
- the app adds its own encryption (for example encrypting chats with a key of its own).

A quick confirmation on an archive: `nm -U HarborPhone.app/HarborPhone | grep -c CCryptoBoringSSL`
should print `0`. If BoringSSL is ever linked, set the key to `YES` and answer the questions as
"standard encryption algorithms beyond what iOS provides".
