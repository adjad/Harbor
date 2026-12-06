# Harbor documentation

Start with the root [README](../README.md) for what Harbor is and how to run it.

## Privacy, terms and compliance

- [../PRIVACY.md](../PRIVACY.md) — the privacy policy: what Harbor reads, where it keeps it, what
  can leave the device.
- [../TERMS.md](../TERMS.md), [../SUPPORT.md](../SUPPORT.md),
  [../THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) — terms of use, getting help, and the
  software, models and data Harbor uses from others.
- [ai-act.md](ai-act.md) — intended purpose, the EU AI Act and other AI and online-safety laws.
- [export-compliance.md](export-compliance.md) — cryptography inventory and export classification.
- [training/AB2013.md](training/AB2013.md) — training-data documentation for Harbor's tuned models.
- [store/](store/README.md) — App Store submission kit and the owner's checklist.
- [screenshots/](screenshots/README.md) — where the README images came from, and why they are not
  for store use.
- [platforms.md](platforms.md) — Slack, Discord, WhatsApp (only in builds that turn it on) and the
  "People can ask Harbor" bot.
- [vault.md](vault.md) — the optional encrypted vault.

## System reference

- [technical-overview.md](technical-overview.md) — how Harbor is built, in one
  page: tools, assistant layer, memory, safety, models and engines, running
  from source, layout and state on disk (moved here from the root README).
- [ASSISTANT_ARCHITECTURE.md](ASSISTANT_ARCHITECTURE.md) — the assistant layer
  (commitments, scheduler, brief, outbox, connectors).
- [SMART_SEARCH_DESIGN.md](SMART_SEARCH_DESIGN.md) — the four-tier ⌘⇧F search.
- [BEHAVIOR_ENGINE.md](BEHAVIOR_ENGINE.md) — routine learning, predictions
  and nudges (`HARBOR_BEHAVIOR=1`).
- [inference-providers.md](inference-providers.md) — per-role local, remote and
  cloud inference bindings.
- [REMOTE_INFERENCE.md](REMOTE_INFERENCE.md) — remote-only inference: every
  role on one user-configured server (`HARBOR_REMOTE_ONLY=1`), read/write.

## Other platforms

- [../linux/README.md](../linux/README.md) — the minimum Linux build (unreleased).
- [linux/DESIGN.md](linux/DESIGN.md) — the fuller design for Linux (notchless
  surface on every desktop, what replaces each Apple app, the llama.cpp engine
  on NVIDIA, AMD and Intel GPUs, packaging). Mostly not built; the
  per-subsystem detail is under [linux/subsystems/](linux/subsystems/).
- [../ios/README.md](../ios/README.md) — Harbor for iPhone (unreleased).

## Tools and routing

- [LING_TOOL_CALLING_RELIABILITY.md](LING_TOOL_CALLING_RELIABILITY.md) — how
  the resident model behaves under tool pressure, and what compensates.
- [routing_stress/](routing_stress/) — the 1,000-prompt routing corpus. These
  Markdown files are the **source**; `scripts/build_routing_stress_suite.py`
  compiles them into `test_fixtures/routing_stress/`, and
  `scripts/report_routing_stress_suite.py` writes results back into
  `routing_stress/results/` (generated, not tracked).

## Build, release and QA

- [build-release.md](build-release.md) — the sealed local candidate build.
- [SIMULATION_QA.md](SIMULATION_QA.md) — the non-mutating release gate.
- [DEBUGGING.md](DEBUGGING.md) — local problem reports, private trace history, and offline Today replay.
- [PERFORMANCE.md](PERFORMANCE.md) — UI/backend speed: the perf harness (`scripts/perf/`) and before/after numbers.
- [../TESTING.md](../TESTING.md) — manual test plan.
- [google-cloud-setup.md](google-cloud-setup.md) — Google Cloud project, tester list and OAuth client for Connect Google.
- [releases/](releases/) — curated release notes, one page per version; start with [0.1.10](releases/0.1.10.md).

## Working notes

Plans, diagnoses and backlogs written while Harbor was being built. Each says so at the top; none
is a statement of what Harbor does today.

- [HARBOR_OVERVIEW.md](HARBOR_OVERVIEW.md) — the long-form system history: every subsystem, what
  was broken, and how it got that way.
- [RESEARCH_TOOL_PLAN.md](RESEARCH_TOOL_PLAN.md) — Research mode's design and implementation status.
- [TYPED_TASK_ENGINE_PLAN.md](TYPED_TASK_ENGINE_PLAN.md) — the typed task engine that replaced
  free-form tool selection for common tasks.
- [CONVERSATION_MEMORY_PLAN.md](CONVERSATION_MEMORY_PLAN.md) — conversation memory design
  (proposed; no extraction or migration has run).
- [PROACTIVE_ATTENTION_PLAN.md](PROACTIVE_ATTENTION_PLAN.md),
  [BROWSER_ASSISTANT_IMPLEMENTATION_PLAN.md](BROWSER_ASSISTANT_IMPLEMENTATION_PLAN.md),
  [ROUTING_DIAGNOSIS.md](ROUTING_DIAGNOSIS.md)
- [DEMO_TEST_PROMPTS.md](DEMO_TEST_PROMPTS.md) — manual prompt checklist, including notch and
  display checks.
- [OPTIMIZATION_BACKLOG.md](OPTIMIZATION_BACKLOG.md), [STABILITY_PLAN.md](STABILITY_PLAN.md)

## Working in this repo

- [design/apple-ui-refresh/](design/apple-ui-refresh/) — UI concept prototype
  and exports.

Completed per-branch handoffs are intentionally **not** kept here. They are in
git history; `CHANGELOG.md` is the durable record of what shipped.
