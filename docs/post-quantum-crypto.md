# Post-quantum cryptography in Harbor

This page lists every cryptographic use in the repository, says whether a large
quantum computer would break it, and records what moved to post-quantum methods,
what is already safe, and what Harbor cannot change. Last full inventory:
2026-12-03, against `main` at 870a0f5.

## How to read the classification

- **Quantum-vulnerable**: public-key cryptography that Shor's algorithm breaks:
  RSA, finite-field and elliptic-curve Diffie-Hellman (ECDH, X25519), and
  ECDSA/EdDSA signatures (P-256, Ed25519).
- **Quantum-safe enough**: symmetric primitives and hashes at 256-bit strength.
  Grover's algorithm only halves their security level, so AES-256,
  ChaCha20-Poly1305, SHA-256/384/512, and HMAC or HKDF with 256-bit keys keep at
  least 128-bit security. 256-bit random tokens are in the same class.
- **Out of Harbor's control**: cryptography done by Apple, the operating system,
  or a third-party service or protocol. Harbor can only follow the vendor.

## Summary

| Area | Before | Now | Class |
| --- | --- | --- | --- |
| Mac mini offline-runtime publisher signature (`infra/mac-mini/artifact_signature.py`) | RSA (PKCS#1 v1.5) with SHA-256 through `/usr/bin/openssl` | **ML-DSA-65** (FIPS 204) through CryptoKit, schema 2, the default. RSA schema 1 is verified only under a pinned schema 1 trust file | migrated |
| Key agreement | none in Harbor's code | none | n/a (nothing to migrate) |
| Encryption at rest | none in Harbor's code | **Encrypted vault** (opt-in): `~/.moe` on an AES-256 encrypted APFS image, random 256-bit key in the Keychain ([vault.md](vault.md)) | quantum-safe enough (symmetric only, no public-key step) |
| AES-128 | none | none | n/a |
| SHA-1 or MD5 used for security | none | none | n/a |
| HMACs, hashes, tokens | HMAC-SHA256 with 256-bit keys, SHA-256, CSPRNG tokens | unchanged | quantum-safe enough |
| TLS, Apple code signing and notarization, Tailscale/WireGuard, Google OAuth, IMAP, GitHub | vendor | vendor | out of our control |

There is **no Sparkle** (or any other auto-updater) in Harbor, so there is no
Sparkle EdDSA key to migrate. There is **no** X25519/ECDH, P-256, Ed25519,
`SecKey`, Secure Enclave key, JWT signing, AES or ChaCha20 anywhere in Harbor's
own Swift, Python, JavaScript or build code.

## What moved: mini publisher signatures to ML-DSA-65

`infra/mac-mini/artifact_signature.py` authenticates the offline runtime bundle
that a publisher hands to a Mac mini node. It was the only quantum-vulnerable
primitive Harbor itself chose.

- **Algorithm.** Schema 2 statements are signed with ML-DSA-65 (NIST FIPS 204,
  security category 3) using CryptoKit's `MLDSA65`, with the domain-separation
  context `harbor-mini-offline-runtime-v2`. Public keys are 1952 bytes, signatures
  3309 bytes, private keys a 32-byte seed.
- **Why not a hybrid signature.** CryptoKit has no composite ML-DSA + Ed25519
  type, and the task asked for ML-DSA. A pure ML-DSA-65 signature at category 3 is
  NIST's recommended general-purpose post-quantum signature.
- **How it runs.** Python has no ML-DSA library in Harbor's dependencies, and none
  is clearly justified (pyca `cryptography` is not shipped, on purpose; see
  `service/attachment_child.py`). The module therefore embeds a ~50-line Swift
  helper (`PQ_HELPER_SWIFT`) and compiles it once per process with
  `/usr/bin/swiftc` into a private 0700 temporary directory, re-hashing the binary
  before every use. The compile directory is removed at once and the binary's at
  exit. `HARBOR_PQ_DEVELOPER_DIR` may name an Xcode 26 used only for this helper,
  so a Mac whose selected Xcode stays on the pinned toolchain can still verify. The source is embedded, not shipped as a file, because the
  receiver runs on the mini as concatenated Python source. The seed reaches the
  helper only as an inherited descriptor (`/dev/fd/N`); the statement goes in on
  stdin; nothing secret is in argv, the environment, output or a temporary file.
- **Formats (versioned).**
  - Trust file schema 2: `{"schema_version":2,"keys":{SHA256_OF_TEXT: BASE64_ML_DSA_65_PUBLIC_KEY}}`.
  - Statement schema 2: as schema 1, with `"schema_version":2` and `"algorithm":"ml-dsa-65"`.
  - Schema 1 (RSA PEM trust, `rsa-sha256` statements) is unchanged.
- **No downgrade.** The pinned trust file's schema decides the algorithm, and the
  statement must carry the same schema. An RSA envelope, an RSA key placed in a
  schema 2 trust file, or an ML-DSA envelope relabelled as schema 1 are all
  refused. Once a node is given a schema 2 trust pin it never accepts RSA.
- **Migration of persisted state.** The node's release ledger
  (`{"schema_version":1,"release_sequence":N,"statement_sha256":...}`) does not
  depend on the algorithm and is not rewritten. A publisher rotating from RSA to
  ML-DSA signs the next release (higher sequence) with ML-DSA under a schema 2
  trust file; the node keeps its ledger, accepts it, and still refuses replays
  and lower sequences. There was no encrypted data to re-encrypt.
- **Signing tool.** `build-support/sign_mini_artifact.py` signs schema 2 by
  default (`--key-fd` is the ML-DSA seed, `--public-key` a file holding the base64
  public key; the key id is the SHA-256 of that base64 text without a trailing
  newline). The public key for a seed comes from
  `artifact_signature.ml_dsa_public_key(fd)`.
  `--legacy-rsa` still signs schema 1 for nodes that cannot run ML-DSA yet.
- **Tests.** `tests/test_artifact_signature.py` runs every case for both schemas
  (ML-DSA cases skip only where CryptoKit lacks ML-DSA; `HARBOR_REQUIRE_PQ=1`
  makes that a failure), plus new tests for downgrade refusal, the schema-fixes-
  algorithm rule, seed handling, and the RSA-to-ML-DSA ledger rotation.
  `scripts/pq_signature_check.py` is a dependency-free check run by the new
  `Post-quantum publisher signatures (macOS 26)` CI job.

### Why RSA schema 1 is still verified

ML-DSA in CryptoKit needs the macOS 26 SDK to compile and macOS 26 to run. The
repository's pinned toolchain is Xcode 16.4 / Swift 6.1.2 (`build-support/toolchain.json`),
the PR build jobs run on `macos-15`, `node_prep.py` refuses to build the
primary's Keychain helper unless the selected `/usr/bin/swiftc` is exactly that
Swift 6.1.2, and the app's minimum is macOS 14. A primary or mini whose selected
toolchain is that pin cannot build the ML-DSA helper unless
`HARBOR_PQ_DEVELOPER_DIR` points at an installed Xcode 26 (otherwise verification
fails closed). Removing schema 1 now would leave such nodes unable to install anything.
Schema 1 is therefore kept for verification only under a schema 1 pin and for
signing only with an explicit `--legacy-rsa`. **Remove schema 1 once the pinned
toolchain moves to Xcode 26 and every mini node has a schema 2 trust pin.** There
is no built-in production publisher key, so no deployed node is known to depend
on schema 1 today.

## Already quantum-safe enough (no change)

| Use | Where | Primitive |
| --- | --- | --- |
| Browser bridge frame MAC (app/extension/service) | `app/Sources/HarborApp/BrowserBridge.swift`, `service/browser/bridge_protocol.py` | HMAC-SHA256, 32-byte Keychain key |
| Phone gateway ping proof and device token | `ios/Sources/HarborPhoneKit/GatewayClient.swift`, `service/phone_gateway/store.py` | HMAC-SHA256 keyed by SHA-256 of a 32-byte token; token stored as SHA-256 |
| Email-reply send envelope | `service/assistant/email_reply_api.py` | HMAC-SHA256, per-process 32-byte key, 16-byte nonce |
| Attachment save seal, Gmail behavior cache proof | `service/attachment_save.py`, `service/gmail_behavior_history.py` | HMAC-SHA256, per-process 32-byte keys |
| Mini pagination cursors | `mini/store.py` | HMAC-SHA256, 32-byte key |
| Managed live-QA backend proofs | `build-support/managed_live_qa/secure_backend.py`, `native_main.swift` | HMAC-SHA256 |
| Salted opaque ids (not auth) | `service/attention/runner.py`, `service/proactive/accuracy_check.py` | HMAC-SHA256, 16- and 32-byte salts |
| App-to-service, gateway, mini and Air bearer secrets | `service/local_http.py`, `service/gateway_link.py`, `mini/http.py`, `air/air_periodic.py`, `app/Sources/HarborApp/BackendCredentials.swift` | 256-bit CSPRNG secrets, constant-time compare |
| Keychain items | `BrowserBridgeCredentials.swift`, `BackendCredentials.swift`, `SettingsLoader.swift`, `StudyCredentialStore.swift`, `ios/App/Keychain.swift`, `service/config/*` | Generic passwords holding random or provider secrets; no asymmetric keys |
| Integrity pins | `build-support/*.lock`, `toolchain.json`, `engine.py`, `bootstrap_uv.py`, `SHA256SUMS`, corpus and skill-trust hashes | SHA-256 |
| OAuth PKCE | `service/gmail_source.py` | S256 (SHA-256), 64-byte verifier |
| Token and nonce generation | Python `secrets`/`os.urandom`, Swift `SecRandomCopyBytes`/`SystemRandomNumberGenerator`, extension `crypto.randomUUID` (ids only) | CSPRNG |
| Identifiers and dedupe keys | many `sha256(...)[:N]` calls | SHA-256 (not security) |

### SHA-1 that stays (not security)

`service/study/canvas_parse.py`, `service/study/generate.py` and
`service/attention/corpus.py` use truncated SHA-1 only to make stable ids for
Canvas items and mail rows (and `scripts/toolbench/cases.py` for test cases).
Nothing relies on collision resistance there, and these ids are persisted, so
changing the hash would orphan saved Study items. They are left as they are.
`scripts/resign_local_install.py` pins a certificate by its SHA-1 leaf hash in a
code-signing requirement: that is Apple's requirement-language identifier for the
local development certificate, not a choice of algorithm. MD5 appears only as a
command name in shell-policy lists, never as a hash.

## Out of Harbor's control

| What | Who | Notes |
| --- | --- | --- |
| Developer ID code signing, notarization (`notarytool`, ES256 API-key JWT), Gatekeeper, `codesign --verify`, `SecStaticCodeCheckValidity` | Apple | Classical signatures in Apple's PKI. Ad-hoc signatures (the default public build) carry only SHA-256 code-directory hashes. |
| TLS for cloud models, Google APIs, web fetches | Apple `URLSession`; Python `ssl` with `certifi` roots | Key exchange is whatever the OS stack and server negotiate. macOS 26 `URLSession` offers the hybrid X25519MLKEM768 group where servers support it; Python's linked OpenSSL decides for httpx. No pinning in Harbor. |
| Phone-to-Mac, primary-to-mini and Air links | Tailscale (WireGuard: X25519, ChaCha20-Poly1305; Tailscale SSH) | Harbor adds no TLS on top of the tailnet; WireGuard's X25519 handshake is classical, so recorded traffic is exposed to a future quantum attacker ("harvest now, decrypt later"). That includes the primary's export of the mini's `mini-inference` and `mini-node` credentials over Tailscale SSH (`infra/mac-mini/node_prep.py`). Harbor's own bearer tokens and HMACs on top are symmetric. |
| Gmail OAuth, Gmail API, IMAP, Canvas, Google Drive | Google, mail providers, Instructure | Their TLS and token formats. |
| GitHub Actions pins and git object ids, SPM revisions | GitHub, git | SHA-1 object ids; git's SHA-256 transition is upstream. |
| oMLX engine signature (`TeamIdentifier` check) | oMLX vendor, Apple | Apple code signing. |

## Risks and follow-ups

- **Toolchain.** ML-DSA needs Xcode 26 and macOS 26. Until the pinned toolchain
  and CI images move, the macos-15 jobs test only the legacy RSA schema. The
  separate macos-26 job runs `scripts/pq_signature_check.py` (sign, verify,
  tamper, substitution, both downgrade directions, RSA-to-ML-DSA ledger
  rotation); the full ML-DSA pytest cases, including the node_prep and receiver
  integration, run only on a macOS 26 Mac (locally with `HARBOR_REQUIRE_PQ=1`).
  The job is not yet part of the required `Verified macOS artifact` check.
- **Helper compile.** Verification compiles a Swift helper on first use (a few
  seconds) and needs `/usr/bin/swiftc` with the macOS 26 SDK on the verifying Mac.
  Without it, ML-DSA verification is refused (fails closed).
- **Tailnet links.** Credential export to the mini and the phone, mini and Air
  links rely on WireGuard's classical key exchange. A Harbor-level post-quantum
  channel (for example X-Wing / ML-KEM-768 + X25519 from CryptoKit) would be new
  protocol work, and the app's macOS 14 minimum and the iOS side would need
  matching OS versions; it is not done here.
