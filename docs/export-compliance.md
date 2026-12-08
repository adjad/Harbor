# Export compliance and cryptography

What cryptography Harbor uses, how that answers Apple's export questions and the US export rules,
and what only the owner can file or decide. This is the project's own record, not legal advice;
items marked **owner or counsel** need a person with authority to decide or sign.

Last reviewed: 5 December 2026, on `main` after commit `fb0b938`. The iPhone app's own record is
[ios/docs/export-compliance.md](../ios/docs/export-compliance.md); the two agree.

## Summary

- Harbor contains **no proprietary or non-standard cryptography**. It uses standard algorithms
  only, mostly through the operating system.
- Harbor's own cryptography is for **authentication, integrity and signatures**, not for hiding
  data, with one exception: the optional encrypted vault, which is macOS's own disk-image
  encryption.
- Harbor has **no user-facing encryption or password tool**. Older documents listed
  `encrypt_file`, `keychain_store`, `keychain_read` and `generate_password`; those tools were
  retired in the 182 to 100 tool consolidation and no longer exist.
- The Mac app bundles **third-party TLS** (OpenSSL inside the bundled CPython, and the TLS stacks
  inside the bundled oMLX engine). That is standard encryption that is not provided by macOS. It
  matters only for a Mac App Store build, which does not exist.

## Inventory

| What | Where | Algorithm | Purpose | Provided by |
| --- | --- | --- | --- | --- |
| HTTPS from the Mac app's Swift code | `URLSession` throughout `app/` | TLS | Network | macOS |
| HTTPS from Harbor's Python service | `service/inference/attributed_transport.py` (`ssl.create_default_context` with certifi's CA list), httpx | TLS | Cloud providers, Google, Hugging Face, web lookups | OpenSSL inside the bundled CPython 3.13 (third-party, standard) |
| HTTPS inside the engine | oMLX 0.8.6rc1 and its packages (CPython 3.11, huggingface-hub; primp is listed in the engine's notices) | TLS | Model downloads | Third-party, standard. Which TLS libraries the engine binaries link was not inspected |
| Encrypted vault (optional, off by default) | `app/Sources/HarborApp/HarborVault.swift`, `service/vault.py` | AES-256 (`hdiutil create -encryption AES-256`) | Encrypts Harbor's data folder at rest | macOS |
| Keychain items | `BrowserBridgeCredentials.swift`, `StudyCredentialStore.swift`, `PlatformCredentialStore.swift`, `ios/App/Keychain.swift` | OS key storage, `SecRandomCopyBytes` | Keys and tokens | macOS / iOS |
| Browser-bridge frame MAC | `app/Sources/HarborApp/BrowserBridge.swift` | HMAC-SHA256 | Authentication | CryptoKit |
| iPhone pairing proof (`harbor-phone-ping-v1`) | `ios/Sources/HarborPhoneKit/GatewayClient.swift`, `service/phone_gateway/` | HMAC-SHA256 over a labelled nonce, SHA-256 key derivation | Authentication | CryptoKit / Python `hmac` |
| File and download hashes | `StudyFindMaterials.swift`, `SettingsLoader.swift`, `AssistantDelivery.swift`, model downloads on Mac and iPhone | SHA-256 | Integrity | CryptoKit / Python `hashlib` |
| Mac mini artifact signatures | `infra/mac-mini/artifact_signature.py`, [post-quantum-crypto.md](post-quantum-crypto.md) | ML-DSA-65 (FIPS 204); legacy RSA signatures read for old artifacts | Signatures | Standard library implementations |
| Random ids and tokens | about 50 service files | Python `secrets`, `hashlib`, `hmac` | Tokens, ids, integrity | Python standard library |
| iPhone app | see [ios/docs/export-compliance.md](../ios/docs/export-compliance.md) | TLS via `URLSession`, CryptoKit SHA-256 and HMAC | Network, integrity, authentication | iOS. swift-crypto resolves to CryptoKit on Apple platforms; no BoringSSL is linked |
| Link to the paired Mac | Tailscale | WireGuard | Network | Tailscale, a separate product the user installs; Harbor does not bundle it |

**Harbor's own message formats** (the pairing proof, the browser-bridge frames, the email-reply
send envelope in `service/assistant/email_reply_api.py`, the Mac mini cursors) are compositions of
HMAC-SHA256 and SHA-256 with 256-bit keys. They provide authentication and integrity only, and
their specifications are public in this repository. They are not proprietary or non-standard
cryptography for Apple's questions or for the US rules.

**AI model weights** are not part of any Harbor download. They are third-party open weights that
the app fetches from Hugging Face at run time, under their own licences. The project has not found
a current export control specific to them; this is unverified, so recheck with counsel before
relying on it.

## Per channel

| Channel | Encryption key in Info.plist | What to answer | Documents |
| --- | --- | --- | --- |
| GitHub release ZIP (Mac) | None. App Store Connect never reads this build. | Nothing to answer. | None. See "US export rules" below. |
| iPhone app on the App Store | `ITSAppUsesNonExemptEncryption` = `NO` in `ios/App/Info.plist` | The app uses only encryption provided by iOS, plus authentication and integrity. | None. Not affected by France's declaration. |
| Mac App Store build | Not built, and not eligible as the app stands (see [store/mac-distribution.md](store/mac-distribution.md)). The shared `plist()` in `build-support/pipeline.py` deliberately leaves the key out. | If a store build is ever made: set `ITSAppUsesNonExemptEncryption` = `YES` in that build only and answer "standard encryption algorithms in addition to those in the operating system" (decision EXP-03, recommended option A). | The French encryption declaration if the Mac app is sold in France (EXP-04), otherwise none. |
| Safari extension | Not embedded in any app today. | Nothing. If it is ever embedded, the host app's key covers it. | None. |

## US export rules

- **No notification email.** The US rule that asks for an email to BIS and the NSA before
  publishing encryption source code (15 CFR 742.15(b)) applies to non-standard cryptography.
  Harbor has none, so no email is needed. Counsel may still prefer a one-time courtesy email with
  the repository address. *Determination recorded 5 December 2026; owner or counsel to confirm.*
- **GitHub release.** The source is public and the ZIP is built from it, so the project's reading
  is that the GitHub release is not subject to the export rules and needs no report
  (15 CFR 734.3(b)(3), 742.15(b)). *Owner or counsel to confirm.*
- **App Store builds.** Apple exports them from US servers. If either store build is classified
  as mass-market encryption (5D992.c), counsel decides whether an annual self-classification
  report is due; for exports in 2026 it would be due by 1 February 2027. Apple's guidance says the
  report is not needed where only exempt encryption is used, which is the iPhone app's position.
  *Owner or counsel to decide (EXP-06).*

## France

Apple asks for a French encryption declaration only when an app with standard, non-OS encryption
is distributed on the App Store in France. The iPhone app does not need one. A Mac App Store build
would: the owner either files the declaration (signed by the owner or counsel) and uploads it in
App Store Connect, or leaves France out of that app's territories. *Owner decision (EXP-04);
recommended: leave France out unless a Mac App Store build is actually made.*

## Re-check when

- the iPhone app's packages change (swift-crypto, swift-huggingface, swift-transformers) or any
  code imports `CryptoExtras`, `_CryptoExtras` or `CCryptoBoringSSL`;
- Harbor adds its own encryption of data (for example encrypting chats with a key of its own), or
  any cipher or protocol of its own;
- a Mac App Store build is started;
- the bundled CPython or engine changes how it does TLS.
