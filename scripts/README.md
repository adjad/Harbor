# Harbor scripts index

Harbor's scripts currently live flat in `scripts/` because CI workflows (`.github/workflows/`),
`build-support/`, Simulation QA, and tests reference their paths directly. See
[docs/REPO_TIDINESS_PLAN.md](../docs/REPO_TIDINESS_PLAN.md) for the planned Phase 2 subdirectory
reorganization.

> **Safety note:** Automated gates (`harbor-build`, `run_simulation_qa.py`,
> `test_replay_failure_fixes.py`, and the `test_*_contract.sh` scripts) are isolated and
> non-mutating. Live/manual helpers (`run.sh`, `replay_prompts.py`, `test_all_tools.py`,
> `test_mail_reply_live.sh`, `gmail_connect.py`, `install_cache_fixtures.sh`, `seed_real_apps.sh`,
> `resign_local_install.py`) touch `~/.moe`, local apps, or a running Harbor instance — read their
> header comments before running them.

---

## Build, release & local development

| Script | Purpose |
| --- | --- |
| `harbor-build` | Main build/test/package CLI entry point (`build-support/pipeline.py`). |
| `package_app.sh` | Compatibility wrapper around the sealed candidate packaging flow. |
| `resign_local_install.py` | Re-signs a verified local `Harbor.app` with the "Harbor Dev" identity so TCC grants survive installs ([docs/local-install-resign.md](../docs/local-install-resign.md)). |
| `run.sh` | Starts the local Python backend on `:8765` (expects oMLX on `:8000`). |
| `build_browser_extension.py` | Packages the Linux browser extension for Chromium and Firefox. |
| `harbor-node-prep` | Primary Mac / Mac mini provisioning CLI (fixture-only by default; `--live` required for reads/writes). |
| `harbor-model-led-preview` | Isolated user-run preview launcher for model-led routing (never installs or mutates config). |
| `make_icon.swift` | Generates Harbor's "Daybreak" app icon artwork. |
| `pq_signature_check.py` | Dependency-free ML-DSA-65 publisher-signature verifier for CI. |
| `export_linux_vectors.sh` | Regenerates `tests/linux/vectors/` from `tests/LinuxVectors.swift`. |
| `linux_part_lists.py` | Aggregates per-part Linux test/skip/socket/thread/timer lists (`tests/linux/<part>/`). |
| `swiftc_nested_sandbox.sh` | Shared helper sourced by SwiftUI contract scripts running inside nested sandboxes. |
| `render_onboarding_tour.sh` | Renders onboarding tour PNGs and crossfade frames to a target folder for visual review. |
| `gmail_connect.py` | Interactive CLI helper to connect Harbor to read-only Gmail. |

---

## QA, Simulation & native contract gates

### Gate runners & verification

| Script | Purpose |
| --- | --- |
| `run_simulation_qa.py` | Runs Harbor's deterministic, non-mutating Simulation QA gates ([docs/SIMULATION_QA.md](../docs/SIMULATION_QA.md)). |
| `qa_affected.py` | Selects changed-only Simulation QA gates for fast development rounds. |
| `test_replay_failure_fixes.py` | Complete isolated Python regression gate runner (pytest + legacy script modules). |
| `check_browser_contracts.py` | Cross-runtime check of synthetic browser acceptance/rejection/round-trip contracts. |
| `engine_smoke.py` | Starts a private bundled engine and exercises chat and embeddings APIs. |
| `engine_kernel_cap_check.py` | Checks bundled engine Metal threadgroup handling on the local GPU. |
| `release_performance.py` | Exact-candidate release performance benchmark and fail-closed receipt checker. |
| `test_all_tools.py` | Exercises registered tools live and reports outcomes (manual; live side effects). |
| `test_model.py` | Ad-hoc live pipeline probe against any locally installed model. |
| `test_retrieval.py` | Measures semantic tool retrieval accuracy against the tool menu. |
| `verify_tool_calling.py` | Live resident-model tool-calling check using synthetic sources and fake tools. |

### Native Swift & shell contract scripts

All `test_*_contract.sh` and pure Swift check scripts run inertly without launching Harbor or
touching real user data unless explicitly marked **live/manual** below:

| Script | Purpose |
| --- | --- |
| `test_answer_copy_contract.sh` | Copy control under Ask answers. |
| `test_ask_shortcut.sh` | Ask shortcut validation, display formatting, persistence, and voice key. |
| `test_brief_time.sh` | Pure Brief lede and time-of-day presentation logic. |
| `test_brief_time_view.sh` | Full `NotchBriefView` / `BriefContent` rendering under its own `sandbox-exec` (manual; see [TESTING.md](../TESTING.md)). |
| `test_chat_contract.sh` | Harbor window chat reducer, history, titles, grouping, and store. |
| `test_diagnostic_report.sh` | Diagnostic report redaction, serialization, and same-user journal reader. |
| `test_display_geometry.sh` | Notch/monitor overlay layout geometry and hover-intent rules. |
| `test_first_run_setup.sh` | First-run onboarding window pure logic checks. |
| `test_mail_reply_contract.sh` | Pure AppleScript generation checks for `MailReplyScript.swift`. |
| `test_mail_reply_live.sh` | **Manual/live (`--live-prepare`):** briefly opens and discards real Mail reply drafts. |
| `test_markdown_contract.sh` | Production Markdown block parser contract. |
| `test_notch_motion.sh` | Frame-by-frame motion evidence for `OverlayView`. |
| `test_overlay_transition.sh` | Notch panel motion, collapse holds, tabs, settings, setup card, and inline reports. |
| `test_proactive_contract.sh` | `workspace.proactive` decoding and presentation contract. |
| `test_release_interactions.sh` | Synthetic production UI interaction contract. |
| `test_research_library_contract.sh` | Research library models against inert transport and fixtures. |
| `test_search_contract.sh` | Smart Search state model (`SearchModel`) with inert dependencies. |
| `test_today_contract.sh` | `TodayModel` and planner contract (including inline reports). |
| `test_vault_contract.sh` | Encrypted vault checks against real `hdiutil` images in a scratch directory. |

---

## Benchmarks, evaluations & diagnostics

### Suites & subpackages

| Entry | Purpose |
| --- | --- |
| `perf/` | Performance measurement harness (`isolated_service.py`, `measure.py`, `report.py`, `stub_engine.py`; see [docs/PERFORMANCE.md](../docs/PERFORMANCE.md)). |
| `toolbench/` | Hermetic tool-calling benchmark package (`cases/*.yaml`, `conversations.yaml`, runner, scorer, matchers, world, report). |
| `run_toolbench.py` | Entry point for the `toolbench/` scorecard across models on Harbor's model-led Ask turn. |

### Benchmarks & micro-measurements

| Script | Purpose |
| --- | --- |
| `bench_brief_render.sh` | Synthetic Brief open-to-content and card-section re-render timing. |
| `bench_idle_memory_worker.py` | Measures the idle memory worker against a synthetic job queue. |
| `bench_latency_changes.py` | Offline capture and synthetic local-inference latency comparison. |
| `bench_ondevice_perf.py` | On-device LLM performance benchmark against oMLX. |
| `bench_receipt_delivery.swift` | Receipt delivery latency benchmark for `HarborClient.swift` / `AgentSend.swift`. |
| `bench_routing_overhead.py` | Offline comparison of cached vs uncached lexical router ranking. |
| `bench_transport_overhead.py` | Alternating A/B timing of desktop oMLX transport qualification. |
| `email_commitment_extraction_bench.py` | Synthetic commitment/deadline extraction benchmark for old mail. |
| `email_profile_fact_bench.py` | Synthetic profile-fact and reminder extraction benchmark for old mail. |
| `linux_voice_bench.py` | Measures candidate Linux speech models on CPU. |
| `long_email_digest_recall.py` | Recall benchmark for long-email digests (`service/tools/email_digest.py`). |
| `measure_ask_history.py` | Model-free measurement of long-chat history sent per Ask turn. |
| `measure_long_chat_recall.py` | Model-free measurement of long-chat recall visibility. |
| `measure_sync_unchanged.py` | Measures service sync cost: full post vs `/assistant/sync/unchanged`. |
| `measure_tool_schema_tokens.py` | Measures prompt token cost of built-in tool schemas (full vs terse). |
| `time_markdown_stream.sh` | Benchmarks the Markdown block parser on a ~12k-char streamed answer. |

### Routing, planner & model evaluations

| Script | Purpose |
| --- | --- |
| `audit_router_prompts.py` | Static auditor for adversarial router prompts (no model or tool execution). |
| `build_routing_stress_suite.py` | Compiles `docs/routing_stress/*.md` into `test_fixtures/routing_stress/`. |
| `check_routing_stress_permissions.py` | Exercises real policy/confirmation/agent code with scripted tool proposals. |
| `convert_heldout_to_corpus.py` | Converts the frozen comparison held-out set into routing-quality corpus format. |
| `eval_arms.py` | Compares Harbor behavior arms on the same prompts using isolated backends. |
| `eval_core.py` | Shared machinery for human-graded evaluations. |
| `eval_ling.py` | Terminal UI for human-graded resident-model evaluation. |
| `eval_ling_tasks.py` | Prompt set for human-graded Ling-3.0-tiny evaluation. |
| `eval_planner.py` | Evaluates the planner loop with synthetic tool execution. |
| `eval_planner_fakes.py` | Synthetic tool outputs used by `eval_planner.py`. |
| `eval_prompt_composition.py` | Audits per-step prompt token breakdown (system rules, tool schemas, history). |
| `eval_research.py` | Offline evaluation harness for Harbor Research. |
| `eval_router_adversarial.py` | Runs adversarial router prompts in intercepted test mode. |
| `eval_server.py` | Web UI server for human-graded evaluations (serves `eval_ui.html`). |
| `eval_ui.html` | Front-end page served by `eval_server.py`. |
| `grade_historical_routing.py` | Strict router-only grader for prompts from debug exports. |
| `grade_routing_stress_strict.py` | Fail-closed strict grader for routing-stress outputs. |
| `report_routing_stress_suite.py` | Generates summary reports from saved routing-stress results. |
| `run_multiturn_eval.py` | Multi-turn (2–5 turn) Ask evaluation through production's model-led turn. |
| `run_routing_stress_suite.py` | Runs the routing-stress suite with real router/model/policy and synthetic tools. |
| `run_workflow20_benchmark.py` | Validates Workflow20 corpus, diagnoses offline routing, or grades observations. |
| `run_workflow20_model_pilot.py` | Offline prep for model-assisted Workflow20 pilot runs. |
| `run_workflow_user_suite.py` | Runs the user-style workflow suite against installed Harbor. |
| `score_routing_quality.py` | Scores the real router against the held-out routing-quality corpus. |

### Diagnostics, replay & accuracy checks

| Script | Purpose |
| --- | --- |
| `attention_snapshot.py` | Freezes Mail/Messages caches and commitments store for offline debugging. |
| `brief_accuracy_check.py` | Counts-only accuracy check of the Brief against local Mail and Messages. |
| `demo_prompts.json` | Prompt list consumed by `demo_sweep.py`. |
| `demo_sweep.py` | Runs `demo_prompts.json` against an isolated Harbor instance. |
| `harness_report.py` | Read-only breakdown of agent-turn timings from the local diagnostics journal. |
| `mail_date_resolver_check.py` | Exercises `service/attention/resolve.py` on mail date phrases. |
| `replay_attention.py` | Labels a sample of messages and scores attention predictors. |
| `replay_diagnostic.py` | Offline Today replay or metadata timeline playback (never runs the agent). |
| `replay_prompts.py` | Replays prompts against a **live** Harbor backend on `:8765` (see [TESTING.md](../TESTING.md)). |
| `replay_prompts_regression.json` | Regression prompt set for `replay_prompts.py`. |

---

## Training data & manual test fixtures

| Script | Purpose |
| --- | --- |
| `build_lora_dataset.py` | Builds an `mlx-lm` LoRA dataset from local Harbor usage logs. |
| `harvest_training_data.py` | Simulates user turns through the Harbor pipeline to harvest SFT data. |
| `merge_lora_data.py` | Merges harvested-simulation and real-usage SFT datasets. |
| `export_short_descriptions.py` | Exports terse tool descriptions for dataset rendering. |
| `harbor_daily_prompt_suite.py` | Builds and runs the 1,000-prompt daily-usage test suite. |
| `harbor_testdata.py` | Seeds/clears tagged `[Harbor QA]` test records and builds `test_fixtures/cache/` ([TESTING.md](../TESTING.md)). |
| `install_cache_fixtures.sh` | Backs up `~/.moe/cache` and swaps in synthetic Messages/Mail/Notes fixtures. |
| `restore_cache_backup.sh` | Restores `~/.moe/cache` from the backup created by `install_cache_fixtures.sh`. |
| `seed_real_apps.sh` | Opt-in helper that creates tagged `[Harbor QA]` items in Calendar, Reminders, and Notes. |
| `clear_real_apps.sh` | Removes exactly the `[Harbor QA]` items created by `seed_real_apps.sh`. |
