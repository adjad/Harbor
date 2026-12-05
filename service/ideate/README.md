# Ideate's service

Ideate is the notch tab for creative work: brainstorming, refining an idea, sketching the
rough shape of something, and first drafts. It is a conversation, nothing more. It runs on
Harbor's own **General** model, the one Ask uses (the bundled default is
`gemma-4-E4B-it-oQ4e-mtp`), so it never loads a second model. It never runs a command,
never writes a file outside its own record of the conversation, and never acts on the Mac.

The tab is `app/Sources/HarborApp/NotchIdeateView.swift`, with its client model in
`IdeateModel.swift` and its pure layer (modes, status, transcript) in `IdeateKind.swift`.

## Files

- `api.py`: the routes. Every write goes through `native_only`, like Meetings and Study.
- `runner.py`: one turn at a time, the streamed draft, Stop, errors, and the conversation
  the model sees (`messages_for`).
- `store.py`: ideas on disk.
- `config.py`: the system prompt, the four modes' prompts and every number.

`main.py` hands the runner its model call with `runner.configure(stream=…, model_info=…)`:
`_ideate_stream` resolves the `general` role exactly as `/chat` does (Harbor's engine, the
person's own local provider or their cloud model), takes the foreground so background model
work stands down, and streams typed events with thinking off.

## Modes

The raw values are shared with `IdeateKind.swift`; never rename one. Each adds one short
paragraph to the system prompt (`config.KIND_PROMPTS`).

| Mode | What the reply is |
| --- | --- |
| `brainstorm` (default) | 8 to 12 distinct one-line ideas, then the two worth exploring first |
| `refine` | what's strong, what's shaky, the questions that matter, a sharper version |
| `sketch` | an outline, a flow, or a small plain-text diagram in a `text` block |
| `write` | a first draft and two short alternatives in another tone |

A follow-up may switch the mode (`kind` on `/message`); the tab's "Refine it", "Sketch it" and
"Draft it" chips do that. The system prompt asks for short Markdown and never a table (Ask's
house style).

## Routes

- `GET /ideate/status` → `{available, reason, model, on_device, busy, kinds}`
- `GET /ideate/ideas` → `{ideas: [{id, name, kind, status, created_at, updated_at}]}`
- `POST /ideate/ideas` `{prompt, kind, name?}` → the idea, its first turn started
- `GET /ideate/ideas/{id}?after=<seq>` → the idea, `events` after seq, `draft` (the reply so
  far) and `thinking`
- `POST /ideate/ideas/{id}/message` `{text, kind?}` · `POST /ideate/ideas/{id}/cancel`

Event: `{seq, kind, text, mode?, ts}` with kind `user`, `text` (one whole reply), `done`,
`error` or `stopped`. Status: `idle|running|done|failed|cancelled`.

## Turns

One turn at a time across all ideas: the engine serves one request at a time and Ask shares the
model. The reply grows in memory and every poll reads it (the tab polls about three times a
second), so the words appear as they come; when the turn ends the whole reply is written as one
`text` event. Stop keeps what was written. A model error ends the turn with one plain line. No
token for `STALL_S` seconds ends it too; before the first token it waits `FIRST_TOKEN_S`, longer on
a chip that reads the prompt slower (`runner.first_token_limit`, `service/inference/throughput.py`).

Ideate needs no memory of its own: it uses the model Ask already has loaded, so it works on every Mac
Harbor does, 16 GB included. (The 24 GB floor in the old coding Ideate was for its own model.) An idea left answering when the service stopped is
marked failed the next time it is read.

The model sees the system prompt, the mode, and the newest turns that fit `HISTORY_CHARS`
(about 2.5k tokens), with the very first prompt always kept. Same-role neighbours are joined
so roles alternate (Gemma's template requires it).

## On disk

`<Harbor data folder>/ideate/ideas/<id>/{meta.json, events.jsonl}`, where the data folder is
`service.paths.MOE_DIR` (`HARBOR_HOME` moves it). The id is 8 random lowercase letters and
digits. Projects from the old coding Ideate (`ideate/projects/`) are left where they are and
never read.

## History

Until December 2026 Ideate was a coding agent (the Pi harness under `sandbox-exec` on
Inkling 2 Mini, with tool approvals, an engine hold and a GPU memory row). That was removed:
see `docs/ideate/PLAN.md` D19, the decision log for that version. Its research notes and
mockups were removed; they are in the history of Harbor 0.1.9 and earlier.
