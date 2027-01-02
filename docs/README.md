# Harbor documentation

Start with the root [README](../README.md) for what Harbor is and how to run it, and
[../scripts/README.md](../scripts/README.md) for the script and test-runner index.

---

## Active specs & guides

### Product, UI & features

- [CHAT_WINDOW.md](CHAT_WINDOW.md) — Harbor's notch panel (Ask, Brief, Day, Meet/Study/Ideate,
  six-section Settings, inline reports) and the Harbor window (chats, Today, Memory, Research).
- [STUDY_TAB.md](STUDY_TAB.md) — Study tab: Canvas and Google Drive sources, study material
  generation, and cloud-provider disclosures.
- [../service/ideate/README.md](../service/ideate/README.md) — current creative-only Ideate
  design (`brainstorm`, `refine`, `sketch`, `write` on the shared General model).
- [SMART_SEARCH_DESIGN.md](SMART_SEARCH_DESIGN.md) — the four-tier `⌘⇧F` Smart Search
  (Phases S0–S3 shipped; S4–S5 deferred design proposals).
- [platforms.md](platforms.md) — Slack, Discord, WhatsApp (only in builds that turn it on), and
  the "People can ask Harbor" bot.
- [vault.md](vault.md) — the optional encrypted vault (`~/.moe` at-rest encryption).

### System architecture & inference

- [technical-overview.md](technical-overview.md) — how Harbor is built in one page: tools,
  assistant layer, memory, safety, models and engines, running from source, layout and state on
  disk.
- [ASSISTANT_ARCHITECTURE.md](ASSISTANT_ARCHITECTURE.md) — the assistant layer (commitments,
  scheduler, brief, outbox, connectors).
- [BEHAVIOR_ENGINE.md](BEHAVIOR_ENGINE.md) — routine learning, predictions, and nudges
  (`HARBOR_BEHAVIOR=1`).
- [inference-providers.md](inference-providers.md) — per-role local, remote, and cloud
  inference bindings.
- [REMOTE_INFERENCE.md](REMOTE_INFERENCE.md) — remote-only inference (`HARBOR_REMOTE_ONLY=1`).
- [LING_TOOL_CALLING_RELIABILITY.md](LING_TOOL_CALLING_RELIABILITY.md) — how the resident model
  behaves under tool pressure, and what compensates.
- [post-quantum-crypto.md](post-quantum-crypto.md) — cryptographic inventory and post-quantum
  posture across the repository.

### Privacy, terms & compliance

- [../PRIVACY.md](../PRIVACY.md) — privacy policy: what Harbor reads, where it keeps it, and
  what can leave the device.
- [../TERMS.md](../TERMS.md), [../SUPPORT.md](../SUPPORT.md),
  [../THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) — terms of use, getting help, and
  third-party notices.
- [ai-act.md](ai-act.md) — intended purpose, the EU AI Act, and related AI/online-safety laws.
- [export-compliance.md](export-compliance.md) — cryptography inventory and export
  classification.
- [training/AB2013.md](training/AB2013.md) — California AB 2013 training-data documentation for
  Harbor's tuned models.
- [store/](store/README.md) — App Store submission kit and owner's checklist.
- [screenshots/](screenshots/README.md) — screenshot provenance note and store-screenshot rules
  (current README cutouts live in `docs/images/readme/`).

### Build, release & QA

- [build-release.md](build-release.md) — the sealed local candidate build and release pipeline.
- [local-install-resign.md](local-install-resign.md) — local "Harbor Dev" re-signing so macOS
  TCC grants survive installs.
- [SIMULATION_QA.md](SIMULATION_QA.md) — the non-mutating release gate.
- [DEBUGGING.md](DEBUGGING.md) — local problem reports, private trace history, and offline
  Today replay.
- [PERFORMANCE.md](PERFORMANCE.md) — UI/backend speed, perf harness (`scripts/perf/`), and
  before/after numbers.
- [../TESTING.md](../TESTING.md) — manual test plan and test-suite entry points.
- [google-cloud-setup.md](google-cloud-setup.md) — Google Cloud project, tester list, and OAuth
  client for Connect Google.
- [REPO_TIDINESS_PLAN.md](REPO_TIDINESS_PLAN.md) — Phase 2 structural refactor blueprint
  (splitting large backend monoliths and organizing `scripts/` subdirectories).

### Other platforms

- **Linux (CI-built, not yet publicly released):**
  - [../linux/README.md](../linux/README.md) — overview, install commands, capabilities, and
    current gaps.
  - [linux/BUILD_PLAN.md](linux/BUILD_PLAN.md) — active architecture, module ownership, and
    interface contracts.
  - [linux/RELEASE.md](linux/RELEASE.md) — packaging formats (`.deb`, `.rpm`, `.pkg.tar.zst`,
    `.tar.xz`), signing, and update design.
  - [linux/INSTALL_FOR_AN_ASSISTANT.md](linux/INSTALL_FOR_AN_ASSISTANT.md),
    [linux/vault.md](linux/vault.md), [linux/voice.md](linux/voice.md),
    [linux/BROWSER_LINK.md](linux/BROWSER_LINK.md) — Linux subsystem guides.
  - [linux/DESIGN.md](linux/DESIGN.md) and [linux/subsystems/](linux/subsystems/) — full
    per-subsystem Linux design specifications.
- **iPhone (unreleased):** [../ios/README.md](../ios/README.md)
- **Companion nodes:** [../air/README.md](../air/README.md),
  [../mini/README.md](../mini/README.md),
  [../infra/mac-mini/README.md](../infra/mac-mini/README.md)

### Corpora & contracts

- [routing_stress/](routing_stress/INDEX.md) — the 1,000-prompt routing stress corpus
  (Markdown source compiled into `test_fixtures/routing_stress/` by
  `scripts/build_routing_stress_suite.py`; results are generated under `routing_stress/results/`
  and untracked).
- [workflow20/CONTRACT.md](workflow20/CONTRACT.md) and
  [workflow20/MEETING_APPROVAL.md](workflow20/MEETING_APPROVAL.md) — Workflow20 contracts.

---

## Working notes & historical plans

Plans, diagnoses, prototypes, training archives, and backlogs written while Harbor was being
built. None of these is a statement of what Harbor ships today unless linked above.

- [HARBOR_OVERVIEW.md](HARBOR_OVERVIEW.md) — long-form historical system reference.
- [ideate/PLAN.md](ideate/PLAN.md) & [ideate/wildcard-tabs.md](ideate/wildcard-tabs.md) —
  historical pre-D19 coding-agent Ideate plan, decision log (D1–D19), and tab exploration
  (plus SwiftUI mockups in [ideate/mockups/](ideate/mockups/README.md)).
- [engine/](engine/) — oMLX bundled-engine re-pin logs (`0.8.2` through `0.8.7`).
- [training/](training/README.md) — r1–r5.1 Ask LoRA training rounds, builders, and eval notes
  (private datasets excluded; see [training/AB2013.md](training/AB2013.md) for compliance).
- [design/apple-ui-refresh/](design/apple-ui-refresh/README.md) — conceptual UI exploration
  prototype and offline verification script.
- [RESEARCH_TOOL_PLAN.md](RESEARCH_TOOL_PLAN.md),
  [TYPED_TASK_ENGINE_PLAN.md](TYPED_TASK_ENGINE_PLAN.md),
  [CONVERSATION_MEMORY_PLAN.md](CONVERSATION_MEMORY_PLAN.md),
  [PROACTIVE_ATTENTION_PLAN.md](PROACTIVE_ATTENTION_PLAN.md),
  [BROWSER_ASSISTANT_IMPLEMENTATION_PLAN.md](BROWSER_ASSISTANT_IMPLEMENTATION_PLAN.md),
  [ROUTING_DIAGNOSIS.md](ROUTING_DIAGNOSIS.md),
  [DEMO_TEST_PROMPTS.md](DEMO_TEST_PROMPTS.md),
  [OPTIMIZATION_BACKLOG.md](OPTIMIZATION_BACKLOG.md),
  [STABILITY_PLAN.md](STABILITY_PLAN.md).
- `HARBOR_TOOL_ACTIVATION_INVENTORY.json` — dated tool inventory snapshot still consumed by the
  routing-stress build/report scripts (not a live tool list).

---

## Release notes

Curated release notes, one page per version, in [releases/](releases/):

- Latest: [0.2.5](releases/0.2.5.md)
- Previous: [0.2.4](releases/0.2.4.md), [0.2.3](releases/0.2.3.md), [0.2.2](releases/0.2.2.md), [0.2.1](releases/0.2.1.md), [0.1.10](releases/0.1.10.md),
  [0.1.9](releases/0.1.9.md), [0.1.8](releases/0.1.8.md), [0.1.7](releases/0.1.7.md),
  [0.1.6](releases/0.1.6.md), [0.1.5](releases/0.1.5.md), [0.1.0](releases/0.1.0.md)

Completed per-branch handoffs are intentionally **not** kept in `docs/`. They live in git
history; [../CHANGELOG.md](../CHANGELOG.md) is the durable record of what shipped.
