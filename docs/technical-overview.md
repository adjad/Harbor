# Harbor: technical overview

How Harbor is built: the agent loop and its tools, the assistant layer, memory, safety, models and
engines, running from source, and where state lives. This used to be the second half of the README;
the README now covers the product. For the long-form system reference see
[HARBOR_OVERVIEW.md](HARBOR_OVERVIEW.md), and for the index of every document see [README.md](README.md).

## What it does

**Chat overlay — ⌥Space.** A top-centre panel with three fixed tabs (Ask, Brief and Day)
plus up to two optional tabs chosen from Meet, Study and Ideate, adapting to your display. On a MacBook with a notch it hangs from the notch: collapsed it is a
small black bar wrapped around the camera housing, and hovering it opens the panel. On a Mac
without a notch (M1 Air, 13" Pro, iMac) nothing is drawn: the menu-bar icon is the anchor and
carries the status (working, due today, setup unfinished), and pushing the pointer against the
top-centre edge opens the same panel as a card under the menu bar. On an external monitor a
small capsule sits under the menu bar. Hover opens it only after a brief dwell, never while a
mouse button is held (so dragging a file past the notch doesn't trigger it), and never again
under a pointer that simply stayed put after you closed it. Layout follows the displays live,
so plugging in a monitor or changing resolution re-fits it. Streaming replies, markdown,
session history, per-action confirmation prompts.

**Smart Search — ⌘⇧F.** Ask a question about whatever document is on screen and
get a grounded answer. Four tiers stream out as they land, each independently
failable: **T0** literal matches (~1 ms), **T1** BM25 lexical, **T2** semantic
(embeddings, fused with T1 via RRF), **T3** a synthesized answer with citations.
Deliberately not ⌘F — Carbon would claim that system-wide and break native find
everywhere. Never swaps the resident chat model.

**Research mode.** Type `/research` (or open Research from the Harbor window), enter a
question, and Harbor shows an editable plan inside the notch's Research mode, then streams
the run and finished report (with saved jobs kept in the Harbor window's Research Library). The orchestrator runs an
iterative, multi-round search loop — it keeps searching only the subquestions
that still lack independent-source coverage, checks sources for topical
relevance before fetching, and stops once coverage is met, two rounds add
nothing new, or the depth's budget runs out. Fetching prefers a source's own
official API where one exists (Wikipedia's Action API, the Internet Archive)
over scraping HTML, with a Wayback Machine fallback when a live page is
unreachable. Evidence is atomic, exact-quote, and host-validated — the model
never invents a citation — and conflicting claims across sources surface as a
"Disagreements" section rather than being silently resolved. The live view
shows searches, accepted/failed sources with a quality class, pause/cancel, and
steering. The finished report's citation drawer shows the exact passage behind
each claim and exports to Downloads. A Research Library keeps finished reports
in the main app. Search queries and page requests go to the public web;
planning, evidence, and synthesis remain local.

**Operating the Mac.** The agent loop drives about 90 built-in tools across these areas:

| Area | Examples |
| --- | --- |
| Shell & files | `run_shell`, `read_file`, `write_file`, `list_dir`, `find_files`, `organize_files`, `move_path` |
| Apps & system | `open_app`, `quit_app`, `toggle_setting`, `system_status`, `screen_capture`, `clipboard_read/write`, `window_control` |
| Calendar & reminders | `get_upcoming`, `get_past_events`, `add_calendar_event`, `find_free_time`, `add_reminder` |
| Mail, Messages, Notes | `summarize_emails`, `send_email`, `triage_inbox`, `summarize_messages`, `send_message`, `search_notes` |
| Contacts | `lookup_contact`, `list_contacts`, `manage_contacts` |
| Web & research | `web_search`, `web_fetch`, `wikipedia_summary` |
| Memory | `remember`, `recall`, `forget` |
| Timers & speech | `set_timer`, `manage_timers`, `text_to_speech` |
| Everyday utilities | `get_weather`, `convert_units`, `get_stock_price`, `travel_time`, `find_place`, `calculate`, and more |
| Authoring | `create_tool` |

Because a long tool list measurably degrades selection, each request sees a
narrowed subset rather than the whole list — built from the request's read *and* write
intent, so a "summarize this and send it" request keeps the sending tool. An
ambiguous route retrieves its menu by lexical shortlist (a cross-encoder
reranker is available for comparison but is not the default: the lexical top-20
scored 40/40 at ~4.4 ms against the reranker's 39/40 at ~1.08 s).

**Typed task engine** (`service/tasks/`). For the task shapes that have to be
right every time, the model interprets language and application code decides
everything else. A request compiles into a typed plan; the **engine** resolves
its slots — dates, recipients, source references, reply targets — against real
records between compile and execute, and the executor only runs a plan whose
slots are all grounded. Missing information becomes a specific question instead
of a guess, and an outbound plan carries its exact recipient, account, and
scheduled time through corrections. `service/workflows/` is the same idea for
longer multi-turn flows, held in a persistent state machine that runs *before*
ordinary routing.

**Assistant layer.** The Swift app syncs Calendar, Mail, Messages, and Notes into
the backend (TCC permissions are per-process, and only the signed app bundle can
get a coherent "Harbor" prompt). A background scheduler runs lead-time rules over a
commitments store and pushes reminders over SSE; there's a daily brief on a
configurable schedule that separates human mail from automated senders, and an
outbox that holds outbound mail/messages for approval before anything is sent.
Delivery is durable: a queued send records a receipt, reconciles against the
native app's own result, and recovers orphaned work after a backend restart
rather than claiming a send that never landed. Scheduled sends freeze their
approved time at approval.

Sync is background work, not a composer lock. If a tool or summary is still waiting
for fresh source data, new prompts are queued in order and sent automatically after
the active turn closes. Attachments stay bound to the prompt they were submitted
with, and the composer shows the queue count.

**Memory.** Server-side conversation sessions persisted to SQLite, with a
token-budgeted context builder that keeps a fixed working set (and summarizes)
so a long chat can't blow the memory budget. Alongside it: a fact store
(`remember` / `recall`, pinnable) fed by a conservative background capture pass
that only records attributable, complete user statements; entity tracking; and a
bounded **connections** investigator that proposes links between local records,
each backed by an exact excerpt and marked for review — an email's sender field
is treated as an observation, not proof of identity. A shared identity block
states who the user *is* in every second-person prompt, so "your post got 439
likes" in a group chat isn't misattributed to the user.

**Skills & MCP.** Skills are installable folders (`~/.moe/skills/<name>/SKILL.md`)
that contribute trigger-matched instructions and shell/script-backed tools —
new capabilities without code changes, running through the normal policy engine.
Harbor bundles two multi-turn conversational workflows: `@interview-me` for
clarifying intent one question at a time, and `@idea-refine` for exploring and
converging on a focused concept. They can also activate from their natural
trigger phrases and remain active until completed or stopped.
MCP covers the other half: any server configured in `~/.moe/mcp.json` (Notion,
Linear, GitHub, Postgres…) contributes its tools to the same loop. The file must be
yours and writable by no other account (`chmod 600 ~/.moe/mcp.json`); `harbor doctor`
says why one isn't used.

**Safety.** Every tool declares a category; `service/config/policy.yaml` decides
allow / confirm / deny. `read_only` makes Harbor inspect-only — including through
shell, where view-only strings cannot write — `full_access` auto-runs routine work,
and a safety floor blocks catastrophic commands (`rm -rf /`, `sudo`, disk wipes)
even then, so a prompt-injected model can't nuke the machine. A few things ask even
under `full_access`: every AppleScript, and any shell command that could send
something off the Mac, drive another app or read a key or saved sign-in. The card
shows the exact command or script. After Harbor has read a file, page, mail or message
in a turn, a Shortcut, a call, a web request or an action from an MCP server or
skill asks as well. Irreversible
deletes (recursive, wildcard) always show the exact command for approval in every
mode and cannot be pre-approved. Per-tool grants and a `~/.moe/audit.jsonl` log
sit alongside it. Research mode is the same story applied to hostile web content:
it gets search/fetch/read only, never shell/mail/message/calendar/file-write, and
text found on a page is stored as data, never promoted to an instruction. Public
web requests are classified and their consent and effect boundaries frozen at the
request root, so a follow-up can't quietly widen what was authorized.

**When things go wrong.** A failed request explains itself in plain language — a
stopped engine, a memory limit, an over-long conversation each get their own
sentence and, where one exists, a next step; the raw error goes to the debug
export instead of the headline. Debug Mode captures tool-internal model calls
(source plus inner request and response), not just the final output.

### Which model for which Mac

On 16 GB or more, fresh installs use **Gemma Harbor** (Gemma 4 E4B tuned for Harbor, 4-bit with multi-token prediction,
`Neo-Arid/Gemma-Wisp`, about 5.6 GB); on 8 to 15 GB they use Gemma 4 E2B (below). It is the model the first-run window downloads on 16 GB or more, and the engine's per-model
settings for it (sampling, thinking, a 32,000-token context window by default) are written by Harbor itself;
Gemma 4 E2B on 8 GB Macs stays at 16,384 tokens. The
Ling 3.0 tiny builds below stay usable in the detailed setup guide
(**Settings → Models → Setup guide...**) when they are already installed; setup does not offer them for download.
Existing role overrides and working models are preserved: a Mac that already has base Gemma 4 E4B
(`gemma-4-E4B-it-oQ4e-mtp`) keeps using it, but Harbor no longer offers, downloads or repairs it. Mellum remains an optional choice,
marked validation pending. The guide ranks memory fit separately from test status:

| Memory | Recommended | Download | Notes |
| --- | --- | --- | --- |
| 16 GB or more | `Gemma-Wisp` | 5.6 GB from Hugging Face | The default. On 24 GB or more, `Ling-3.0-tiny-oQ6e` (6.6 GB) is the best-quality alternative; on 16 GB, `Ling-3.0-tiny-oQ4e` (4.6 GB) is the smaller one. Tool selection measured 10/10 at 4, 5 and 6 bits (on a 24 GB Mac; not yet re-measured on 16 GB hardware). |
| 8 to 15 GB | `gemma-4-E2B-it-oQ4e-mtp` | 3.9 GB from Hugging Face (`Jundot/gemma-4-E2B-it-oQ4e-mtp`, pinned) | Gemma 4 E2B with its MTP head: the same recipe and template; its engine profile matches base E4B except the context window, pinned at 16,384. Fits the engine's 8 GB admission check with about 0.7 GiB to spare; its KV cache is about 100 MB at 16k tokens. Shown as not validated: not yet measured on Harbor's tool test. Ideate runs on it like Ask. On 16 GB or more it is ranked last: it stays usable if it is already installed, but setup does not list it or offer it for download there. |
| Under 8 GB | not supported | | Setup doesn't offer a model. If you already run a smaller model in another app, such as Ollama or LM Studio, you can connect it in the detailed setup. |

Sizes are the published files' sizes on Hugging Face
(`mlx-works/Ling-3.0-tiny-oQ6e`, `mlx-works/Ling-3.0-tiny-oQ4e`). For Smart Search, also
install `mlx-community/Qwen3-Embedding-0.6B-4bit-DWQ` (0.35 GB). Any other model oMLX
serves can be selected, but it is marked untested. Memory-fit rankings are estimates,
not load guarantees. Harbor preserves the engine's existing memory limits and profile;
a refused load requires an explicit retry after freeing memory or selecting a smaller model.

### Using another local inference app

| App | Default port | What Harbor uses it for |
| --- | --- | --- |
| oMLX | 8000 | Everything, including tool use and Smart Search |
| Ollama | 11434 | Chat and reasoning |
| LM Studio | 1234 | Chat and reasoning |
| llama.cpp (`llama-server`) | 8080 | Chat and reasoning |
| [MTPLX](https://github.com/youssofal/MTPLX) | 8000 | Chat and reasoning — but 8000 is oMLX's port and Harbor refuses it, so start MTPLX on another port |
| Any OpenAI-compatible app | your choice | Chat and reasoning |

Another app connects on `127.0.0.1` only, with no credentials, on a port other than
8000 or 8765. Harbor keeps **tool use on oMLX** until another engine has been shown to call
tools reliably, so a connected app answers reasoning requests but cannot send mail or
touch files. The connection is tested with a real streamed reply before it is saved. Reasoning
prompts are sent to that app, and Harbor cannot verify which program owns a port or what it does
with them, so connect only one you trust. Cloud providers are configured separately; see
[docs/inference-providers.md](inference-providers.md).

## Run from source

```bash
# oMLX must be running (its menu-bar app auto-starts the server on :8000)
./scripts/run.sh                      # Harbor backend on :8765
```

Build a verified local candidate:

```bash
./scripts/harbor-build all --strict-toolchain --output dist/candidate
```

The candidate directory contains a ZIP with `Harbor.app` plus checksums, provenance,
release notes, and Simulation QA evidence. Development source changes do not alter an
installed app until a new candidate is packaged and installed.

Hitting the API directly:

```bash
curl -sN localhost:8765/agent -H 'Content-Type: application/json' \
  -d '{"prompt":"what is on my calendar today?"}'
```

`/agent` routes the request and streams SSE events: `session`, `routed`, `delta`,
`text`, `tool_call`, `confirm`, `tool_result`, `done`, `error`. `/chat` is the
plain-completion path (pass a `role` or a `model`, optional `stream`).

## Build and release

`build-support/` produces an **ad-hoc sealed local candidate**: the Swift app,
tracked backend source and resources, and a relocatable Python runtime installed
from a hash-pinned lockfile, plus a private copy of the oMLX engine. The build never
installs or launches Harbor, verifies the sealed artifact, and keeps signing QA isolated
from simulation. Model weights are not part of the app; the first-run window downloads
them. Ad-hoc sealing carries no
team identity and is **not** notarization. See [docs/build-release.md](build-release.md)
and the non-mutating release gate in [docs/SIMULATION_QA.md](SIMULATION_QA.md).

## Model roster and inference providers

The router emits a **role**; `service/config/models.yaml` resolves it to an oMLX
model id. `~/.moe/config.yaml` overlays that at runtime (Settings writes here).

| Role | Model | Why |
| --- | --- | --- |
| `fast`, `router`, `coding`, `reasoning`, `agent`, `general` | `Gemma-Wisp` once setup applies it (the code defaults still name base `gemma-4-E4B-it-oQ4e-mtp`, so an install that never ran setup keeps working) | one resident model for every text/tool role — no swap, no cold load, no routing decision that hinges on which model a request lands on |
| `research` | defaults to `coding`'s model unless overridden | Harbor Research's plan/query/extraction/synthesis calls; independently settable in Settings |
| `embedding` | `Qwen3-Embedding-0.6B-4bit-DWQ` | Smart Search's T2 retrieval tier; small enough (320 MB) to co-fit with the chat model, so search never evicts it |
| `reranker` | `Qwen3-Reranker-0.6B-mlx-6bit` | optional cross-encoder for tool retrieval; not the default, and it evicts the embedder before use so all three never sit resident together |

Generation roles can instead point to an explicitly configured OpenAI-compatible
endpoint. Harbor keeps embeddings and reranking local, bounds remote responses, and
does not expose arbitrary provider administration routes. Provider credentials belong
in the protected credential store, never YAML or debug exports. See
[docs/inference-providers.md](inference-providers.md).

Quantization matters more than it looks: there is a hard reliability cliff below
4 bits. Measured over 10 reps on a 16-tool ambiguous menu — oQ3e 5/10, oQ3.5e
6/10, **oQ4e 10/10**, oQ5e 10/10, oQ6e 10/10. Below 4 bits the model picks the
wrong tool about half the time and answers confidently, which is silent.

Image attachments require a selected model and endpoint that support image input.
Idle local models auto-unload after a configurable timeout (default 5 minutes).

## Layout

- `service/` — FastAPI agent service.
  - `router/` MoE routing (keyword tiers → LLM fallback; decides `needs_tools`)
  - `agent/` tool loop + interactive approver · `tools/` the tool registry
  - `tasks/` typed task engine (compiler, engine, planner, executor, references)
  - `workflows/` persistent multi-turn workflow state machine
  - `memory/` sessions, context budgeting, facts, capture, connections, identity
  - `assistant/` commitments, scheduler, reminders, brief, outbox, delivery, recovery
  - `research/` Harbor Research: orchestrator, evidence store, web fetcher, ranking
  - `search/` Smart Search (chunker, lexical, embedder, engine, synth)
  - `safety/` policy, grants, audit · `skills/` · `mcp/` · `inference/` oMLX client
  - `setup/` guided-setup logic: hardware tiers, model catalog, engine detection, checklist
  - `errors.py` plain-language error translation · `debug_capture.py` Debug Mode
  - `codex_monitor.py` read-only watch on local Codex tasks
- `app/` — Swift menu-bar frontend (overlay, search panel, research windows,
  settings, OS readers, outbound sender).
- `mini/` and `infra/mac-mini/` — disabled-by-default remote inference and proactive-node infrastructure for a future private Mac mini deployment.
- `build-support/` — the sealed-candidate build pipeline and lockfiles.
- `scripts/` — run, packaging, evaluation, and icon helpers.
- `docs/` — see [docs/README.md](README.md).

## State on disk

Harbor-owned state is stored under `~/.moe/`:
`config.yaml` (role overlay), `harbor_core.db`, `harbor_memory.db`, `harbor_cache.db`
(the SQLite stores; see "Upgrading and downgrading" below), `research_cache/`,
`cache/` (Mail/Messages/Notes snapshots), `behavior.db` + `behavior_runtime.db`,
`gmail.json` (connected Google accounts), `engine/` (the built-in engine, its settings, its
downloaded models and `engine.log`),
`skills/`, `mcp.json`, `grants.json`, `audit.jsonl`, plus small state files for
the brief, delivery receipts, and the Codex monitor.

### Upgrading and downgrading

Before this change each store had its own SQLite file (`sessions.db`, `facts.db`,
`assistant.db`, `research.db`, `attention/ledger.db`, `mail_memory/mail_memory.db`,
`daily-workspace/state.sqlite3`, `cache/attachment_text.db`). Now their tables live in three files:

- `harbor_core.db`: chats and their search index, reminders and the send queue, the Day
  workspace, research and the attention ledger.
- `harbor_memory.db`: remembered facts (with their search index, evidence and suppressions)
  and mail memory.
- `harbor_cache.db`: text Harbor read from attachments. It can be rebuilt.

There are three files rather than one so that the cache can be thrown away without touching
memories, and so that a big mail-memory write never holds the lock chats need. The behavior
engine's `behavior.db` and `behavior_runtime.db` stay separate for now, because that engine
replaces and deletes its files as whole files.

**Upgrading.** The first launch of a build with the new layout moves the old files. Each one is
copied in one transaction, its row counts are checked, the copy is synced to disk, and only then
is the old file moved to `~/.moe/.migrated-legacy/`. The next launch erases that folder once the
new files check out. A forget, a mail-memory erase, an account disconnect or a reset erases it at
once, overwriting the files first. An old file whose copy was lost is the only copy of its
store: it is put back in use with the same erase applied to it (only the forgotten memory or the
disconnected account's rows go), and only a reset wipes such a file whole, so erased rows never
come back and nothing else is lost. An erase that cannot finish (a move in
progress, a damaged new file, an older copy it could not clean) is reported as failed and
recorded in the owner-only `~/.moe/.migrated-legacy-erase-pending`, with the forgotten memory ids
or the disconnected account's address. The next launch finishes it before it puts back or copies
anything, and until then the older copy stays in the archive, untouched. If the copy is interrupted, nothing is lost: the old file
stays in use until its copy is recorded, and the next launch finishes the move. About 1.2 GB of
data moves in about 5.6 seconds on an M-series Mac (measured by the opt-in test
`RUN_STORAGE_TIMING=1 pytest tests/test_sqlite_consolidation.py -k large_home`). The app keeps waiting for the backend while it
does. An old file that an older Harbor changed after it was copied is set aside in
`.migrated-legacy/changed-<run>/` and erased after 30 days.

**Downgrading.** An older build does not know the new files. It finds no `sessions.db` or
`facts.db`, so it starts with empty chats, memories, reminders and mail memory. Upgrading again
brings the data back, because nothing was deleted from the new files. Anything the older build
saved in the meantime goes to `changed-<run>/` when you upgrade again, and is not merged.

Harbor also keeps a read-only eye on local Codex tasks. While Harbor is open, it
quietly polls the local Codex task index and sends a macOS notification only when a task finishes,
fails, or has had no recorded activity for 15 minutes. The first poll is a
baseline, so launching Harbor does not produce a burst of old notifications.

## Docs

[docs/README.md](README.md) indexes everything. The usual entry points:

- [docs/HARBOR_OVERVIEW.md](HARBOR_OVERVIEW.md) — long-form system reference.
- [docs/ASSISTANT_ARCHITECTURE.md](ASSISTANT_ARCHITECTURE.md) — the assistant layer's design.
- [docs/TYPED_TASK_ENGINE_PLAN.md](TYPED_TASK_ENGINE_PLAN.md) — the typed task engine.
- [docs/SMART_SEARCH_DESIGN.md](SMART_SEARCH_DESIGN.md) — the four-tier search.
- [docs/RESEARCH_TOOL_PLAN.md](RESEARCH_TOOL_PLAN.md) — Research mode's design and status.
- [CHANGELOG.md](../CHANGELOG.md) — what shipped.
