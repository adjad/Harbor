# Harbor repository tidiness plan (Phase 2 blueprint)

Phase 1 (`chore/tidy-repo`) removed verified dead clutter, tightened `.gitignore`, fixed
documentation drift against the v0.2.3 codebase, and added navigation maps (`docs/README.md`,
`scripts/README.md`) with zero risk to builds, CI, or tests.

This document outlines the **Phase 2 structural refactors** that are deliberately kept out of a
hygiene-only PR so each refactor can land in its own small, focused, fully tested pull request.

---

## 1. Decomposing the core backend monoliths

Four core files under `service/` currently account for **29,353 lines** (~10% of the entire
`service/` tree):

| File | Current lines | Natural extraction boundaries |
| --- | ---: | --- |
| `service/router/router.py` | 9,619 | `contracts.py` (`_TopicalMailContract`, `routing_guard_contract`), `intents.py` (`has_write_intent`, `confirms_offered_action`, `calendar_is_excluded`, `behavior_route_claim`), `rules.py` (`_Claim`, `rule_route`, regex tables), `decision.py` (`RouteDecision`). |
| `service/agent/loop.py` | 7,156 | `system_prompt.py` (`build_system`, `system_rules_delta`), `skill_activation.py` (`explicit_skill_named`), `attachments.py` (`mark_attachment_turn`), `streaming.py` (SSE step emission), `execution.py` (tool dispatch & retry loop). |
| `service/main.py` | 6,319 | Split FastAPI routes into APIRouter modules under `service/routes/`: `health_models.py` (`/health`, `/models`, `/unload_*`, `/idle_timeout`), `inference_config.py` (`/inference/*`, `/config`, `/setup/*`), `mode_identity.py` (`/mode`, `/stage_mode`, `/identity`), `sessions.py` (`/sessions/*`, `/chats`), `chat_agent.py` (`/chat`, `/agent`), `assistant_api.py` (`/assistant/*`), leaving `service/main.py` as app assembly + lifespan + router registration. |
| `service/safety/policy.py` | 6,259 | `modes.py` (`read_only`, `full_access`, `choose_mode`, `_BadModeFile`), `shell_rules.py` (`read_only_shell_argv`, `shell_forms`, `shell_egress_hit`, `is_destructive_shell`, `plain_delete_targets`, `inert_text_form`), `path_rules.py` (`credential_path_hit`, `private_read_path_hit`, `code_exec_path_hit`), `linux_rules.py` (`linux_harbor_dirs`, `linux_user_folders`, `linux_always_asks`, `linux_lock_action`). |

Secondary large modules to tackle afterward using the same pattern:
- Python: `service/tools/email_tools.py` (5,125 lines), `service/gmail_source.py` (4,539 lines),
  `service/assistant/store.py` (3,517 lines).
- Swift: `app/Sources/HarborApp/ProactiveCards.swift` (4,352 lines), `AppDelegate.swift`
  (4,320 lines), `OverlayModel.swift` (3,648 lines), `FirstRunSetupView.swift` (3,558 lines),
  `NotchDay.swift` (3,280 lines).

### Safe decomposition rules (zero-breakage pattern)

1. **One file per PR, one cohesive vertical slice at a time.** Never combine `router.py` and
   `policy.py` splits in the same PR.
2. **Keep the original module as a re-export facade first.** Many tests in `tests/` import private
   helpers or `monkeypatch.setattr(policy, ...)` / `monkeypatch.setattr(router, ...)`. Re-export
   extracted symbols from the original module and watch for module-level globals mutated by tests
   (read them through the owning module or pass explicit dependencies).
3. **No behavior changes during extraction.** Move code verbatim first; refactor logic in a
   separate follow-up commit so `git diff --color-moved` makes review trivial.
4. **Verify every slice with Simulation QA:**
   ```bash
   .venv/bin/python scripts/test_replay_failure_fixes.py --jobs 2
   ./scripts/harbor-build test --jobs 2
   ```

---

## 2. Reorganizing `scripts/` into subdirectories

`scripts/` currently holds **107 top-level entries**, referenced across **144 files**
(`.github/`: 4, `build-support/`: 2, `tests/`: 52, `service/`: 13, `app/`: 9, `docs/`: 64).
Moving files directly in one shot would break CI workflows, `build-support/simulation.py`,
`scripts/qa_affected.py`, and developer muscle memory.

### Target layout

Keep top-level user-facing entry points at the root of `scripts/` (or via thin shims):
- `scripts/harbor-build`, `scripts/run.sh`, `scripts/run_simulation_qa.py` (keep at root
  permanently — heavily referenced in README, CI, and developer docs).

Group the remaining scripts into focused subdirectories:
- `scripts/contracts/` — the 21 `test_*.sh` native contract scripts and `swiftc_nested_sandbox.sh`
- `scripts/qa/` — `qa_affected.py`, `test_replay_failure_fixes.py`, `check_browser_contracts.py`,
  `engine_smoke.py`, `engine_kernel_cap_check.py`, `release_performance.py`, `verify_tool_calling.py`
- `scripts/build/` — `package_app.sh`, `resign_local_install.py`, `build_browser_extension.py`,
  `pq_signature_check.py`, `export_linux_vectors.sh`, `linux_part_lists.py`, `make_icon.swift`
- `scripts/eval/` — `eval_*`, `run_*eval*.py`, `run_*suite*.py`, `run_toolbench.py`, `toolbench/`,
  `audit_router_prompts.py`, `*_routing_stress_*.py`, `grade_*.py`, `score_routing_quality.py`
- `scripts/bench/` — `perf/`, `bench_*`, `measure_*`, `email_*_bench.py`, `linux_voice_bench.py`,
  `time_markdown_stream.sh`
- `scripts/testdata/` — `harbor_testdata.py`, `install_cache_fixtures.sh`,
  `restore_cache_backup.sh`, `seed_real_apps.sh`, `clear_real_apps.sh`, `demo_*`, `replay_*`,
  `build_lora_dataset.py`, `harvest_training_data.py`, `merge_lora_data.py`

### Safe two-step migration

1. **PR 1 (move + update CI/tests):** Move one group at a time (e.g., `scripts/contracts/` first)
   with `git mv`, update every reference found by `git grep 'scripts/<name>'` across `.github/`,
   `build-support/`, `tests/`, `service/`, `app/`, and `docs/`, and run `./scripts/harbor-build test`.
2. **PR 2 (optional compatibility shims):** Only if external muscle-memory scripts (`package_app.sh`,
   `test_replay_failure_fixes.py`) need a deprecation window, leave a 2-line `exec` wrapper for one
   release cycle before removing it.

---

## 3. Ongoing repository hygiene

- **Keep indexes current:** When adding a new top-level doc or script, add one line to
  `docs/README.md` or `scripts/README.md` in the same PR.
- **Avoid committing auto-generated stubs or unreferenced mockups:** Strip auto-generated PEFT
  checkpoint `README.md` stubs before syncing training artifacts, and delete superseded screenshots
  when replacing README artwork.
- **Run the hygiene scan before opening PRs:**
  ```bash
  python3 -I -B build-support/hygiene_scan.py --base origin/main --head HEAD
  ```
