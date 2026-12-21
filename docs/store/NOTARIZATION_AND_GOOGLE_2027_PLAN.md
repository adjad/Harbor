# Apple Developer ID Notarization Readiness & Google Workspace 2027 AI Agent Plan

*Audited and verified against Harbor source (`HEAD` + `/Applications/Harbor.app`), live macOS signing behavior, and Google's November 24, 2026 Workspace AI Tools Addendum.*

---

## Executive Summary (Plain-English Bottom Line)

1. **Apple Developer ID Notarization:** Harbor already has a strong, security-hardened Developer ID signing and notarization pipeline (`build-support/release.py` and `.github/workflows/harbor-build.yml`), including a local `notarize-dry-run` command. However, because it had never run against a real engine-enabled bundle, this audit uncovered and fixed **three concrete pre-flight blockers** in `build-support/release.py` that would have failed the very first notarized build (`entitlement_role` on engine `.dylib`/`.so` files, an `MH_DSYM` inventory crash on `oMLX 0.8.7`, and Python `zipfile` dropping extended-attribute signatures on `notarization.zip`). Once you enroll in the Apple Developer Program and export your `.p12` + `.p8` credentials, you can run a full notarization dry run directly on your Mac.
2. **Google Gmail & AI Agents (The Truth About the "Ban"):** Google is **not** banning third-party AI agents from Gmail — **but** on **November 24, 2026** Google published the **Workspace AI Tools Addendum**, which enforces sweeping architectural, data-retention, and billing rules on **February 1, 2027** (enforcement) and **April 1, 2027** (usage-based billing). It covers **both** enterprise Google Workspace and personal `@gmail.com` accounts:
   - **Mandatory official MCP routing (Feb 1, 2027):** AI agents cannot call legacy Workspace REST APIs directly (including via third-party wrappers like `workspace-mcp==2.2.0`). They must route through Google's hosted **Workspace MCP servers** (`https://gmailmcp.googleapis.com/mcp/v1`, `calendarmcp`, `drivemcp`, etc.) or `gwscli`, using a dedicated OAuth client flagged **"Use this client for an AI-powered agent"**.
   - **Strict 30-day cap on derived AI memory:** Vector embeddings, memory indexes, profiles, and extracted insights derived from Gmail/Workspace data may not be retained past **30 days**, must be purged immediately upon disconnect/revocation, and may never be used for model training or evals.
   - **Free quota cap & April 1, 2027 Scaled Tier billing:** Free **Standard Tier** caps each Google Cloud project at **5,000 requests/day/product** (composite tools like Gmail search can count as up to 10 requests). Enrolling in **Scaled Tier** bills Gmail, Calendar, and Drive MCP requests **from Request #1** (\$0.10–\$0.50 per 1,000 requests, with zero daily free allowance).
3. **Harbor's Strategic Moat on macOS:** **Apple Mail + Apple Calendar** bypasses Google's third-party AI agent API quotas, Scaled Tier per-request billing, OAuth Testing Mode, CASA audits, and 30-day derived-memory limits completely. A Mac user who adds Gmail in macOS **System Settings › Internet Accounts** gets full local Harbor access (including Harbor's 90-day `mail_memory` scan) with zero Google API cost or policy friction.

---

## Part 1: Apple Developer ID Notarization Readiness

### 1.1 Current Local Mac Verification State

Inspected on this Apple Silicon Mac (`macOS 27.3`, `Xcode 27.0`, `Swift 6.4`):

- **Signing identities:** `security find-identity -v -p codesigning` shows only one local self-signed identity (`"Wisp Dev"`, `TeamIdentifier=not set`). No Apple Developer ID Application certificate is installed yet.
- **Intermediate certificates:** `security find-certificate -a -c "Developer ID" -Z` returns none — Apple's **`Developer ID Certification Authority - G2`** intermediate certificate (`DeveloperIDG2CA.cer`) is not yet installed in Keychain and must be installed alongside the Developer ID certificate so `codesign` can build the trust chain to Apple Root CA.
- **Installed app status (`/Applications/Harbor.app`):** Signed by `"Wisp Dev"` (`flags=0x0(none)`, no Hardened Runtime, `TeamIdentifier=not set`), `spctl` returns `rejected`. Total bundle inventory: **35,134** entries containing **390** signing targets:
  - 5 `MH_EXECUTE` executables: `Contents/MacOS/Harbor`, `Contents/Resources/backend/.venv/bin/python3.13`, `Contents/Resources/bin/uv`, `Contents/Resources/bin/uvx`, and `Contents/Resources/engine/py/bin/python3.11`
  - 362 thin arm64 `.dylib` / `.so` libraries (`MH_DYLIB` + `MH_BUNDLE`)
  - 21 universal (`cafebabe`) `.dylib` / `.so` libraries
  - 1 `MH_DSYM` companion file (`Contents/Resources/engine/sp/xgrammar/libxgrammar_bindings.dylib.dSYM/Contents/Resources/DWARF/libxgrammar_bindings.dylib`)
  - 1 outer bundle (`Harbor.app`)

### 1.2 Why Developer ID Notarization Fixes Full Disk Access Breaking on Updates

- **Why ad-hoc builds break permissions every update:** Ad-hoc signatures bind macOS TCC grants (Full Disk Access, Calendar, Reminders, Contacts, Microphone, Automation, Accessibility, Screen Recording) and Keychain ACLs to the executable's `cdhash H"..."`. Every rebuild changes the `cdhash`, so macOS silently invalidates FDA and re-prompts for every other grant.
- **Why `"Wisp Dev"` (`scripts/resign_local_install.py`) is local-dev only:** Re-signing the outer bundle with `"Wisp Dev"` stabilizes the designated requirement (`identifier "com.harbor.assistant" and certificate leaf = H"<sha1>"`) on *your* Mac only. Other Macs reject it via Gatekeeper and must bypass quarantine.
- **What Developer ID fixes permanently:** Developer ID signing establishes a stable Apple-anchored designated requirement bound to `identifier "com.harbor.assistant"` and your Apple Team ID (`subject.OU`). Users upgrading from an earlier ad-hoc or `"Wisp Dev"` build toggle Full Disk Access, Accessibility, and Screen Recording off and back on **once** (already documented in `release.py`'s `NOTARIZED_FIRST_LAUNCH_NOTE`), and **every subsequent notarized Harbor update keeps Full Disk Access, all TCC grants, and Keychain ACLs automatically**.
- **Automatic security upgrade inside Harbor:** Once `backend/.venv/bin/python3.13` runs with Developer ID + Hardened Runtime (`_CS_VALID | _CS_RUNTIME` + Team ID), `service/inference/bundled_peer.py` automatically upgrades engine attestation from `unsigned-dev` to strict `signed` mode, requiring the bundled oMLX engine (`com.harbor.engine.python3`) to match Harbor's exact Apple Team ID.

### 1.3 Audit Findings & Concrete Fixes Landed

Harbor's release driver (`build-support/release.py`) already handled ephemeral keychains, deepest-first signing order (`signing_targets`), `--timestamp`, `--options runtime`, commit-bound immutable entitlements (`BoundEntitlements`), post-signing engine GPU smoke, `xcrun notarytool submit --wait`, `xcrun stapler staple/validate`, and `spctl`. Auditing it against real macOS `codesign` and the real 35,134-file `Harbor.app` uncovered **three release blockers (now fixed)** plus **three watch-outs**:

| # | Finding | Status | Details |
| --- | --- | --- | --- |
| 1 | `verify_signed_entitlements` crashed on all 308 engine `.dylib`/`.so` files | **Fixed in `build-support/release.py`** | macOS `/usr/bin/codesign` embeds `--entitlements` **only** on executables (`MH_EXECUTE`) and `.app` bundles, silently omitting them on `.dylib`/`.so`/`MH_DSYM`. Previously `entitlement_role()` assigned non-empty `engine.entitlements` to all 309 engine targets, guaranteeing a `BuildError` right after signing. Fixed to assign `"engine"` only to `engine_build.is_engine_python(bundle, target)` (`py/bin/python3.11`) and empty `"python"` entitlements to nested libraries — matching upstream notarized `oMLX.app`. Covered by a new real-`codesign` regression test in `tests/build_pipeline/pipeline_checks.py`. |
| 2 | `signature_insensitive_inventory` crashed on `oMLX 0.8.7`'s `xgrammar` `.dSYM` | **Fixed in `build-support/release.py`** | `Contents/Resources/engine/sp/xgrammar/libxgrammar_bindings.dylib.dSYM/Contents/Resources/DWARF/libxgrammar_bindings.dylib` is a Mach-O `MH_DSYM` (`filetype=10`) with no `__LINKEDIT` or `LC_CODE_SIGNATURE`. `codesign` signs it via extended attributes (`Format=generic`) without touching its file bytes. Previously `_macho_identity()` threw `BuildError: Signed Mach-O payload lacks unique signature container` before signing even began. Fixed via `_is_dsym_macho()` so `MH_DSYM` files are byte-hashed cleanly (verified across all 35,134 files in `/Applications/Harbor.app`). *Follow-up on next oMLX bump:* add `".dSYM"` to `build-support/engine-prune.json` `always_remove_suffixes` and re-lock `engine.lock.json` + `engine_guard/manifest.json` to remove the 788 KB debug bundle entirely. |
| 3 | `notarization.zip` used Python `zipfile` instead of `ditto` | **Fixed in `build-support/release.py`** | Python's `zipfile` (`pipeline.archive()`) strips macOS extended attributes (`com.apple.cs.*`), which would strip generic xattr signatures (such as `libxgrammar_bindings.dylib.dSYM`) before Apple's notary scan. Switched `sign_notarize_and_staple()` to `ditto -c -k --sequesterRsrc --keepParent`, matching Apple's official `notarytool` guidance and `archive-notarized-app`. |
| 4 | **CI Catch-22 in `.github/workflows/harbor-build.yml`** (`macos-15` vs `macOS 26.2+`) | **Open (documented)** | The `release` job specifies `runs-on: macos-15` (matching `toolchain.json`'s pinned `Xcode 16.4` / `Swift 6.1.2`), yet step 1 (`Require macOS 26.2 or later for the engine smoke`) immediately fails on macOS < 26.2 because `oMLX 0.8.7` needs macOS 26.2+. **Fix before first CI-published notarized release:** either update `toolchain.json` (`ci_xcode`/`ci_swift`) and move `preview`/`full`/`release` to GitHub's hosted `macos-26` runner (already used by `engine-gpu` and `pq-signatures`), or run `release` on a self-hosted Apple Silicon macOS 26.2+ runner with Xcode 16.4. Locally, `harbor-build notarize-dry-run` works on macOS 27.3 without `--strict-toolchain`. |
| 5 | Verify `python.entitlements` (empty `<dict/>`) with `laya-coreml` and `uvx` during dry run | **Verify on dry run** | Verified `uv` and `uvx` link solely to Apple system libraries (`otool -L`), `service/documents.py` + `notes/folder.py` `ctypes.CDLL` only load Apple system dylibs, and all `.venv` `.so`/`.dylib`s are re-signed with Harbor's Team ID (passing Library Validation). During the first `notarize-dry-run`, exercise `laya-coreml` (`coremltools`), `uvx`, Apple Events/Mail, voice input, and local engine GPU + `mx.compile` CPU paths. Only if a Python extension needs executable memory under Hardened Runtime should `com.apple.security.cs.allow-unsigned-executable-memory` be added to `build-support/python.entitlements`. |
| 6 | Four tiny `.a` static archives in `backend/.venv` | **Monitor on dry run** | `/Applications/Harbor.app` contains `libitclstub4.3.5.a`, `libitclstub.a`, `libnpymath.a`, and `libnpyrandom.a` inside `backend/.venv`. If `notarytool log` flags any `.a` file as an un-signable archive, prune `*.a` from `backend/.venv` inside `pipeline.py:assemble()`. |

**Entitlements verification (`build-support/*.entitlements`):**
- `build-support/app.entitlements`: `automation.apple-events`, `device.audio-input`, `personal-information.addressbook`, `personal-information.calendars`. Complete for macOS Hardened Runtime (EventKit Reminders shares the calendar entitlement; ScreenCaptureKit, Accessibility, and Full Disk Access use TCC without Hardened Runtime keys; unused Camera/Location/Photos keys are properly omitted).
- `build-support/engine.entitlements`: `cs.allow-jit`, `cs.allow-unsigned-executable-memory`, `cs.disable-library-validation` (applied to `Contents/Resources/engine/py/bin/python3.11`, matching upstream notarized `oMLX.app`).
- `build-support/python.entitlements`: empty `<dict/>` (applied to `backend/.venv/bin/python3.13`, `uv`, `uvx`, and all nested `.dylib`/`.so` libraries).

### 1.4 Turnkey Apple Developer ID & Notarization Checklist

#### Step 1: Apple Developer Account & Credentials (One-Time)
1. **Enroll in the Apple Developer Program** (\$99/year, Individual or Organization; the account name appears in Gatekeeper prompts).
2. **Register Bundle Identifiers** in Certificates, Identifiers & Profiles:
   - Mac app: `com.harbor.assistant`
   - iPhone app: `app.harbor.iphone` (enable **Increased Memory Limit** for Gemma on-device)
3. **Install Apple's G2 Intermediate Certificate** on your Mac (confirmed missing today):
   ```bash
   curl -fsSLo /tmp/DeveloperIDG2CA.cer https://www.apple.com/certificateauthority/DeveloperIDG2CA.cer
   open /tmp/DeveloperIDG2CA.cer   # add to login or System keychain in Keychain Access
   ```
4. **Create a "Developer ID Application" certificate** in Apple Developer Portal (using a CSR from Keychain Access), download and double-click to install into `login` keychain, verify it shows `valid` with `security find-identity -v -p codesigning`, then export the certificate + private key from Keychain Access as `harbor-devid.p12` with a strong password (store outside Git!).
5. **Create an App Store Connect API Key** (App Store Connect › Users and Access › Integrations › App Store Connect API, role **Developer**). Download `AuthKey_<KEYID>.p8` once; record `Key ID` and `Issuer ID`.

#### Step 2: Run Local Notarization Dry Run on This Mac (Before Touching CI)
Because this Mac runs macOS 27.3 (meets `oMLX 0.8.7`'s macOS 26.2+ engine smoke floor), you can verify the entire signing + hardened runtime + engine GPU smoke + Apple notarization + stapling + Gatekeeper chain locally without publishing to GitHub:

```bash
# 1. From a clean commit on main (or your release branch), build an ad-hoc candidate with the engine:
./scripts/harbor-build all --fetch-engine --output dist/notarize-test

# 2. Export the 6 signing/notarization variables into this shell session only (never commit):
export HARBOR_SIGNING_P12_BASE64="$(base64 -i /path/to/harbor-devid.p12 | tr -d '\n')"
export HARBOR_SIGNING_P12_PASSWORD='<p12-password>'
export HARBOR_SIGNING_IDENTITY='Developer ID Application: <Your Name> (<TEAMID>)'
export HARBOR_APPLE_API_KEY_BASE64="$(base64 -i /path/to/AuthKey_<KEYID>.p8 | tr -d '\n')"
export HARBOR_APPLE_KEY_ID='<KEYID>'
export HARBOR_APPLE_ISSUER_ID='<ISSUER-UUID>'

# 3. Sign, smoke-test backend + engine under Hardened Runtime, notarize, staple, and Gatekeeper-check:
./scripts/harbor-build notarize-dry-run --output dist/notarize-test
```

#### Step 3: Verify Output & Inspect Any Rejection Log
- **On success:** `dist/notarize-test-notarize-dry-run/Harbor.app` is Developer ID signed, Hardened Runtime enabled, notarized, stapled, and `spctl`-verified. Double-check:
  ```bash
  spctl --assess --type execute --verbose=4 dist/notarize-test-notarize-dry-run/Harbor.app
  xcrun stapler validate dist/notarize-test-notarize-dry-run/Harbor.app
  codesign --verify --deep --strict --verbose=2 dist/notarize-test-notarize-dry-run/Harbor.app
  ```
  Launch it once and manually verify: (a) Apple Events / Mail read, (b) Calendar + Reminders, (c) Microphone voice input, (d) bundled oMLX local answer (proving `bundled_peer.py` strict Team ID attestation!), (e) `laya-coreml` classification, and (f) Full Disk Access surviving a second reinstall of the same Developer ID build.
- **If Apple returns `Invalid`:** Read the submission ID from `dist/notarize-test-notarize-dry-run-evidence.json` and pull Apple's exact per-file diagnostics:
  ```bash
  xcrun notarytool log <submission-id> \
    --key /path/to/AuthKey_<KEYID>.p8 \
    --key-id "$HARBOR_APPLE_KEY_ID" \
    --issuer "$HARBOR_APPLE_ISSUER_ID"
  ```

#### Step 4: Wire Protected GitHub CI Releases
1. Create GitHub Environments `release` and `release-ad-hoc` (Settings › Environments) with yourself as required reviewer.
2. Add the 6 secrets (`HARBOR_SIGNING_P12_BASE64`, `HARBOR_SIGNING_P12_PASSWORD`, `HARBOR_SIGNING_IDENTITY`, `HARBOR_APPLE_API_KEY_BASE64`, `HARBOR_APPLE_KEY_ID`, `HARBOR_APPLE_ISSUER_ID`) to the **`release` environment only** (never repository-wide).
3. Resolve the `.github/workflows/harbor-build.yml` `macos-15` vs `macos-26` runner Catch-22 (upgrade `toolchain.json` + workflow to `macos-26`, or connect a self-hosted macOS 26.2+ runner).
4. Dispatch `Harbor build` on tag `v<version>` with `publish: true`, verify `gh attestation verify <zip> -R adjad/Harbor`, then enable GitHub **release immutability**.

---

## Part 2: Google Gmail / Workspace AI Agent Policy (Feb 2027) & Verification Plan

### 2.1 Plain-English Answer: Is Google Removing Gmail Access for AI Agents?

**No — it is NOT a full ban.** However, the rumors stem from a **real, major policy and architectural overhaul** that Google announced on **November 24, 2026**: the **Google Workspace AI Tools Addendum** (supplementing the Google APIs Terms of Service) paired with Google's GA hosted **Workspace Model Context Protocol (MCP) servers**.

| Question | What's Rumor vs. What's True |
| --- | --- |
| *"Is Google banning AI agents from Gmail?"* | **False.** AI agents can still access Gmail, Calendar, Drive, Docs, Sheets, Slides, Chat, and Tasks — **if** they follow the new MCP architecture, OAuth client classification, 30-day derived memory limit, and tier quotas. |
| *"Does this affect personal `@gmail.com` accounts, or only paid Workspace enterprises?"* | **Both.** The Addendum applies to any external AI agent / GWS Access Tool accessing Google Workspace APIs, including personal `@gmail.com` consumer accounts (not just corporate domains). |
| *"What happens on **February 1, 2027**?"* | **Mandatory technical & legal enforcement.** External AI agents/harnesses are prohibited from calling legacy Workspace REST APIs directly (including via third-party REST wrappers like `workspace-mcp`). They must route through Google's official hosted Workspace MCP servers (`https://gmailmcp.googleapis.com/mcp/v1`, `https://calendarmcp.googleapis.com/mcp/v1`, `https://drivemcp.googleapis.com/mcp/v1`, etc.) or `gwscli`. Direct REST bypasses violate the anti-obfuscation rule and get throttled to low Standard Tier caps. |
| *"What happens on **April 1, 2027**?"* | **Usage-based billing (Scaled Tier) activates.** Free **Standard Tier** caps each project at **5,000 requests/day/product** (composite tools like Gmail search can count as up to 10 requests!). Moving to **Scaled Tier** (linked billing account) removes the 5K cap, **but Gmail, Calendar, and Drive MCP servers have ZERO daily free allowance on Scaled Tier** — every single request is billed from Request #1 (\$0.10/1K simple lookups, \$0.20/1K creates/edits, \$0.25/1K queries, **\$0.50/1K premium operations including Gmail search & reading threads/files**). |
| *"What is the new OAuth client requirement?"* | Agents must register a dedicated OAuth 2.0 Client ID with **"Use this client for an AI-powered agent"** (`is_agentic`) enabled under Google Auth Platform. Google's Workspace MCP servers reject requests from non-agent OAuth clients. |
| *"What is Form Elicitation?"* | Google's `/mcp/v1` endpoints enforce **server-driven human-in-the-loop approval** (MCP Form Elicitation) before high-risk actions like sending email or modifying/deleting files — matching Harbor's own confirmation-card philosophy! (`/mcp/v1self` exists as a fallback omitting interactive-approval tools.) |
| *"What is the 30-day memory rule?"* | Under the Addendum, AI tools are strictly barred from retaining derived "Google Technical Information" — **vector embeddings, memory indexes, caches, user profiles, and extracted insights/findings** built from Gmail/Workspace data — for **more than 30 days**, and must **purge all derived data immediately on disconnect/revocation**. Model training, fine-tuning, distillation, and evals on Workspace data remain strictly forbidden. |

### 2.2 Codebase Audit: Where Harbor Conflicts with the Feb 2027 Addendum Today

Auditing Harbor's codebase file by file reveals **four concrete gaps** — and **three major strengths** already in place:

#### Gaps to Address Before February 1, 2027

1. **Third-party `workspace-mcp==2.2.0` (`service/google_workspace.py`):**
   - Harbor currently downloads `workspace-mcp==2.2.0` from PyPI via bundled `uvx` (`Contents/Resources/bin/uvx`) and runs it locally over stdio, writing temporary plaintext refresh tokens under `~/.moe/google_workspace/credentials/`.
   - Under the hood, `workspace-mcp==2.2.0` calls legacy Google Workspace **REST APIs** directly — violating the Feb 1, 2027 official MCP mandate and keeping the open verification blocker where `workspace-mcp` can request unverified write scopes on demand.
   - **Action:** Replace `workspace-mcp==2.2.0` with direct connections to Google's official hosted Workspace MCP servers (`https://gmailmcp.googleapis.com/mcp/v1`, `calendarmcp`, `drivemcp`, etc.). Bonus: eliminates PyPI runtime downloads (`MAS-10`/`FLOW-07`), removes plaintext credential files on disk (also unlocking Workspace tools on Linux!), and solves the on-demand write-scope verification blocker via Google's own Form Elicitation.

2. **Direct REST API callers inside Harbor (`service/gmail_source.py` et al.):**
   - `service/gmail_source.py` calls `https://gmail.googleapis.com/gmail/v1/users/me` directly on background timers (`SENT_EVERY=120s`, `HEADERS_EVERY=300s`, `RAW_EVERY=900s`, `HISTORY_EVERY=1800s`).
   - Additional direct REST callers: `service/google_calendar_source.py` (`calendar/v3`), `service/google_tasks_source.py` (`tasks/v1`), `service/study/drive.py` (Drive v3), `service/providers/contacts/google.py` (`people/v1`), `service/providers/calendar/google.py`, and disabled-by-default `service/gmail_behavior_history.py`.
   - **Action:** Route AI-agent-driven Gmail/Calendar/Drive/Tasks/Contacts queries through official Google Workspace MCP endpoints (or `gwscli`), and dramatically reduce background polling cadence so projects stay well under Standard Tier's 5,000 req/day/product cap.

3. **MCP Client Transport & Elicitation Gap (`service/mcp/__init__.py`):**
   - `service/mcp/__init__.py` (line 29) currently implements **stdio transport only** — no Streamable HTTP transport and no MCP Form Elicitation handler.
   - **Action:** Add an authenticated **Streamable HTTP** MCP client (sending the user's OAuth access token directly from the macOS Keychain / Linux keyring to `https://<product>mcp.googleapis.com/mcp/v1` — or `/mcp/v1self` for read-only phase 1) and bridge MCP Form Elicitation prompts into Harbor's existing confirmation-card UI.

4. **Retention Beyond 30 Days & Incomplete Disconnect Purge:**
   - **Gmail REST cache (`service/gmail_source.py:142-154`, `PRIVACY.md:104`):** Currently fetches **`HISTORY_DAYS = 730`** (2 years, up to 2,000 messages) in local mode and **`CLOUD_HISTORY_DAYS = 3650`** (10 years, up to 10,000 messages!) in Cloud-everything mode, cached in `~/.moe/cache` indefinitely until disconnect. **Must cap Gmail-API-sourced caches & history lookback at ≤ 30 days with automatic TTL expiry.**
   - **`mail_memory` 90/200-day scan (`service/mail_memory/runner.py:85-88`, `store.py`):**
     - **Good news on macOS:** On Mac, `mail_memory` (`WINDOW_DAYS = 90`, `CLOUD_WINDOW_DAYS = 200`, prune at 214 days) reads **Apple Mail's local Envelope Index (`MailMemoryReader.swift`)**, NOT the Gmail API (only `gmail_source.tab_message_ids()` touches Gmail to filter Promotions/Social/Forums tabs). So macOS Apple Mail `mail_memory` is **unaffected** by Google's 30-day API rule!
     - **Gap on Linux:** `service/providers/mail/memory.py` reads Gmail API up to 90–200 days and saves profile facts into `facts.db` (`origin='mail'`) with no 30-day TTL. **Must cap Gmail-API-sourced mail memory and extracted facts at ≤ 30 days.**
   - **Derived facts, Study Drive imports, Research, & Chat history (`service/memory/facts.py`, `service/study/drive.py`, `docs/google-cloud-setup.md:255-273`):** Facts remembered during Ask turns about Gmail/Drive, Study guides imported from Google Drive, Research notes citing Workspace data, and Chat transcripts currently have **no 30-day TTL** and are explicitly listed as **"Not erased"** on `Disconnect & erase`. **Action:** Stamp Google-API-derived memory facts, proactive items, and Study Drive imports with `(google_account, derived_at)` provenance so Harbor auto-expires them at 30 days AND deletes them immediately when the user clicks **Disconnect & erase** (or when Google returns `invalid_grant` revocation).

#### What Harbor Already Gets Right (Keep & Highlight!)

- **Zero model training (`service/inference/use_log.py`):** Linking Google permanently pauses "Learn from my use" to count-only metadata and blanks prior content lines on first run.
- **No persistent vector database of Gmail (`service/search/embedder.py`):** Smart Search embeddings are kept in an ephemeral in-memory LRU cache only — never written to disk.
- **Short TTLs already on Brief & attachments (`PRIVACY.md:105,110`):** Brief email summaries expire after 14 days, attachment text expires after 30 days, and both are already erased by `erase_account_data()`.
- **Local-first architecture:** No developer backend ever receives or stores user Google data.

---

### 2.3 Strategic Advantage: Make Apple Mail + Apple Calendar the Primary Mac Path

For macOS users — Harbor's core audience — the single biggest win requires **zero Google verification and \$0 API cost**:

| Dimension | Apple Mail + Apple Calendar (macOS Native) | Direct Google Connect (Shared Built-in Client) | Direct Google Connect (User's Own Personal Mode Client) |
| --- | --- | --- | --- |
| **Google API / MCP Quota** | **Unlimited** (local Envelope Index + EventKit) | 5,000 req/day/product **shared across ALL users** (Standard Tier) | 5,000 req/day/product **for that user alone** |
| **April 1, 2027 Scaled Tier Cost** | **\$0 forever** | Billed to maintainer from Request #1 (\$0.10–\$0.50/1K) if exceeding 5K/day | **\$0** (stays on free Standard Tier) |
| **Google OAuth Verification & CASA** | **Not required** | Required (Branding + Restricted Scope review + likely CASA Tier 2) | **Bypassed** via Google Cloud **Personal Mode onboarding** |
| **30-Day Derived Memory Cap** | **Does not apply** (full 90-day `mail_memory` + long-term memory!) | Strictly enforced (≤ 30 days + revocation purge) | Strictly enforced by Addendum (≤ 30 days) |
| **Works for Gmail + Google Calendar?** | **Yes!** Add Gmail once in macOS **System Settings › Internet Accounts** | Yes | Yes |
| **Works for Drive / Docs / Sheets / Chat / Tasks?** | No (Mail + Calendar + Contacts only) | Yes | Yes |

`app/Sources/HarborApp/OnboardingViews.swift` (lines 303–304) already tells Apple Mail users they can skip Connect Google. Strengthen that copy in Onboarding & Settings so Mac Gmail users know that **adding Gmail in macOS System Settings › Internet Accounts** unlocks unlimited local Brief, Day, Ask, and 90-day Mail Memory without 7-day token expiry or Google API quotas.

---

### 2.4 Step-by-Step Action Plan: Exiting Testing Mode + Feb 2027 Compliance

#### Economics Warning Before Enrolling a Built-in Client in Production
Do the math before launching a single shared built-in OAuth client to thousands of free users:
- Under Standard Tier (**5,000 req/day/project/product**), if Harbor polls Gmail every 5–15 minutes per user, **just 10–25 daily active users** will exhaust the shared 5,000/day Gmail quota!
- If you link a billing account to enroll in **Scaled Tier** after April 1, 2027, **there is no daily free allowance** on Gmail/Calendar/Drive MCP — every search and thread read from every user bills your credit card (\$0.50 per 1,000 premium requests).
- **Recommended product architecture for a free open-source app:**
  1. **Default on macOS:** Apple Mail + Apple Calendar (0 quota, 0 cost, 90-day memory).
  2. **First-class Personal Mode option for Drive/Docs/Linux/web-only Gmail:** Update `docs/google-cloud-setup.md` and Settings › Privacy › Advanced to guide users through Google Cloud's **Personal Mode onboarding** (1-account AI-agent OAuth client -> zero Testing-mode 7-day expiry, zero CASA, zero cost to you, 5,000 free req/day per user).
  3. **Verified Built-in Client (Optional — ONLY if you want 1-click Google Connect for casual users):** Cut background polling drastically (or make built-in Google on-demand in Ask/Study rather than polling every 5 minutes), stay within Standard Tier or budget for Scaled Tier, and complete the updated verification flow below.

#### Step-by-Step Verification & Feb 2027 Migration Roadmap

**Phase 1 — Architecture & Compliance Engineering (Target: Before Jan 15, 2027)**
1. **Add Streamable HTTP MCP + Form Elicitation to `service/mcp/__init__.py`:** Support bearer-token remote MCP servers (`https://gmailmcp.googleapis.com/mcp/v1`, `calendarmcp`, `drivemcp`, `docsmcp`, `sheetsmcp`, `slidesmcp`, `chatmcp`, `tasksmcp`, `peoplemcp`) and map server Form Elicitation requests to Harbor's confirmation card (or ship `/mcp/v1self` read-only first).
2. **Retire `workspace-mcp==2.2.0` (`service/google_workspace.py`):** Route Google Workspace tools directly to Google's official hosted MCP servers using the user's Keychain token. Remove temporary plaintext files in `~/.moe/google_workspace/credentials/` and PyPI runtime downloads.
3. **Migrate direct REST callers or bound them to MCP:** Replace AI-agent REST reads in `service/gmail_source.py`, `google_calendar_source.py`, `google_tasks_source.py`, `study/drive.py`, and `providers/contacts/google.py` with official Workspace MCP calls (or `gwscli`), and dial back background polling intervals.
4. **Enforce the 30-day derived data TTL & complete Disconnect purge:**
   - Cap `service/gmail_source.py` `HISTORY_DAYS` and `CLOUD_HISTORY_DAYS` to `30` (and auto-prune cached Gmail records older than 30 days).
   - Cap Linux Gmail-sourced `mail_memory` to `30` days (keep macOS Apple Mail `mail_memory` at 90/200 days).
   - Tag Google-API-derived `facts.db` entries, proactive items, and Study Drive caches with `google_account` + `derived_at` so they expire automatically at 30 days and purge completely in `erase_account_data()` on disconnect or `invalid_grant` revocation.
   - Update `PRIVACY.md` ("How long things are kept" & "Google" sections) to document the 30-day cap and full disconnect purge truthfully.

**Phase 2 — Google Cloud AI-Agent OAuth Client & Verification (If Shipping a Shared Built-in Client)**
1. **Verified domain + project email:** Buy/verify a custom domain in Google Search Console (not `github.com`), host the Harbor home page + `PRIVACY.md` + `TERMS.md` on it, and set up a dedicated non-personal support/privacy email (`privacy@<domain>`).
2. **Create a dedicated AI-Agent OAuth Client ID:** In **Google Auth Platform › Clients**, create a **Desktop app** OAuth client and **check `"Use this client for an AI-powered agent"`** (`is_agentic`). Do not reuse a legacy non-agent client ID for MCP endpoints (Google rejects non-agent clients).
3. **Minimize restricted scopes before submitting:**
   - Required/core: `gmail.readonly` (Restricted), `drive.readonly` (Restricted — only if Study/Ask Drive stays on built-in client), `calendar.events.readonly` + `calendar.calendarlist.readonly` (check if narrower than `calendar.readonly`), `documents.readonly`, `spreadsheets.readonly`, `presentations.readonly`, `contacts.readonly`, `tasks.readonly`, `tasks`.
   - **Strongly consider dropping `chat.messages.readonly`** (Restricted, Google Workspace-only anyway — doesn't even work on personal `@gmail.com` accounts!) to simplify review and reduce CASA scope.
4. **Record unlisted English demo video** (invented test data only; show `client_id` in browser URL bar, every scope, MCP Form Elicitation approval card, local storage, paused use log, and complete Disconnect & erase).
5. **Publish to Production & Submit in Verification Center** (Brand + Sensitive/Restricted Scope justifications + Limited Use link).
6. **Resolve CASA Tier 2 before paying a lab:**
   - `gmail.readonly` and `drive.readonly` are **restricted scopes**, which normally trigger an **annual CASA Tier 2 assessment** (~4 weeks + authorized lab validation fee, typically \$500–\$1,800/year depending on assessor).
   - Because Harbor runs **100% locally on the user's device** with zero developer backend (using loopback + PKCE, never transmitting Workspace data to any developer server), submit the exact local-only architecture question in `docs/store/google-oauth-verification.md` §(e) to Google's verification team **before** purchasing an assessment.
   - *Important nuance:* If the user opts into a third-party cloud LLM (OpenRouter/OpenAI/Gemini BYO key), Google reviewers may still classify outbound transmission of restricted Gmail/Drive data as triggering CASA Tier 2 — wait for Google's written ruling in the Verification Center thread!
   - If CASA Tier 2 is required and you don't want an annual paid audit for a free app, switch Harbor's public builds to **Apple Mail/Calendar default + Personal Mode BYO OAuth client** (zero CASA, zero Scaled Tier bill).
