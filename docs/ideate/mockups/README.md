# Ideate and Customize Harbor mockups

Real SwiftUI, rendered by the notch QA renderer at 2x (`HARBOR_NOTCH_QA`). Invented data only; nothing contacts the service.
The strip at the top of each notch page is the real `OverlayView` header, mounted and cropped (`NotchQAIdeate.headerImage`).
Setup pages are the real `FirstRunSetupView` on its `.customize` step. The Setup permissions step (`onboarding-2-permissions.png`) and Brief's access rows come from the same renderer.

## Render recipe

```
# all of app/Sources/HarborApp (incl. main.swift) with -D HARBOR_NOTCH_QA, then, with network denied:
swiftc -disable-sandbox -swift-version 5 -D HARBOR_NOTCH_QA -target arm64-apple-macosx14.0 <sources> -lsqlite3 -o ideate-qa
sandbox-exec -p '(version 1) (allow default) (deny network*)' env HARBOR_NOTCH_QA_IDEATE=1 HARBOR_QA_OFFSCREEN=1 HARBOR_NOTCH_QA_OUT=<dir> HARBOR_HOME=<scratch> ./ideate-qa
sandbox-exec -p '(version 1) (allow default) (deny network*)' env HARBOR_NOTCH_QA_ONBOARDING=1 HARBOR_QA_OFFSCREEN=1 HARBOR_NOTCH_QA_OUT=<dir> HARBOR_HOME=<scratch> ./ideate-qa
```

Run the binary under `sandbox-exec` with network denied: mounting `OverlayView` refreshes against the service otherwise.
Name the binary something other than the app so its saved choices (`UserDefaults`) never touch the real app's; both drivers clear their own domain at the end.

Sources: `app/Sources/HarborApp/NotchQAIdeate.swift` (Ideate, strip, Extra tabs row), `NotchQAOnboarding.swift` (You step; `youScenes`).
Ideate fixture: `IdeateModel.qaFixture(kind:state:)` shown in `NotchIdeateView(ideate:cap:)`.

## Ideate tab (`NotchQAIdeate.ideatePages`)

Each is `NotchIdeateView(ideate: IdeateModel.qaFixture(kind: K, state: S), cap: room)` under the header with Ideate selected.

- `ideate-brainstorm-empty.png`, `ideate-refine-empty.png`, `ideate-sketch-empty.png`, `ideate-write-empty.png`: the home page in each mode (`.empty`): the mode chips, the prompt, three starters, Recent and the model line.
- `ideate-brainstorm-answered.png`, `ideate-refine-answered.png`, `ideate-sketch-answered.png`, `ideate-write-answered.png`: one prompt and its reply (`.answered`), then the follow-up chips (More ideas, Refine it, Sketch it, Draft it, Copy) and the reply field.
- `ideate-brainstorm-thinking.png`: `.thinking`, the prompt and "Thinking…" with Stop.
- `ideate-brainstorm-writing.png`: `.writing`, half a reply streaming in, with Stop.
- `ideate-brainstorm-failed.png`: `.failed`, one soft-red line and Try again.
- `ideate-brainstorm-unavailable.png`: `.unavailable`, no General model set.

## Tab strip (`NotchQAIdeate.headerImage`, real `OverlayView` header)

- `tabs-ask-brief-day-ideate-study.png`: `WildcardTabs.set([.ideate, .study])`, Ideate selected.
- `tabs-ask-brief-day-meet-ideate.png`: `WildcardTabs.set([.meet, .ideate])`, Ideate selected.
- `tabs-ask-brief-day-only.png`: `WildcardTabs.set([])`, Ask selected.

## Quick settings

- `settings-tabs-row.png`: `QuickSettingsView(section: .general, cap: nil)`, the whole General section, with Ideate and Study on: the "Extra tabs" row under Tabs. Title, "Add up to 2 tabs next to Ask, Brief and Day", then "Ideate and Study are on · 2 of 2". Picked chips are filled with a checkmark, free ones are outlines with a plus, and Meet is dimmed at the two-tab cap. Below it, "Ideate starts in" with the four modes (Brainstorm, Refine, Sketch, Write).
- `settings-tabs-row-blocked.png`: the same, with Meet pressed at the cap: the amber note "Remove one to add Meet" under the chips (the press state is seeded with `tabsBlockedNote`; hovering shows the same text as a tooltip). The words and the press decision live in `WildcardTabs` (`rowTitle`, `rowSubtitle`, `stateLine`, `countText`, `blockedNote`, `press`).

## Setup, "You" step (`FirstRunSetupView(initialStep: .customize, qaFixture: true)`, 640 pt wide)

- `onboarding-you-personas.png`: nothing chosen yet, the seven personas.
- `onboarding-you-builder-subtypes.png`: `QuaysidePersonaStore.choose(.builderUI)`, "I build things" open with its five subtypes, and the Extra tabs card (the strip, then "Ideate is on · 1 of 2"); UI developer starts Ideate in Sketch.
- `onboarding-you-change-list.png`: `choose(.builderLearn)` (CS student: Study only), Change pressed by a real click: the checklist (Study on; Meet and Ideate free), "Study is on · 1 of 2" and Study's cloud disclosure.
- `onboarding-you-change-list-blocked.png`: the same, then Meet pressed by a real click: "Study and Meet are on · 2 of 2", Ideate dimmed at the cap, and Meet's microphone note.

## Key excerpts

```swift
// Ideate pages
let model = IdeateModel.qaFixture(kind: .brainstorm, state: .answered)
NotchIdeateView(ideate: model, cap: screen.pageContentCap(headerHeight: header))

// Strip: choose tabs, mount the real header
WildcardTabs.set([.ideate, .study])
OverlayView(model: model, corpus: ..., researchModel: ..., todayModel: today, settings: ..., setup: ..., onClose: {})

// You step
QuaysidePersonaStore.choose(.builderLearn)   // sets tabs [.ideate, .study] and the Ideate kind
FirstRunSetupView(setup: s, knowYou: k, google: g, initialStep: .customize, openDetailedSetup: {}, finish: { _ in }, qaFixture: true)
```

## Setup asks for two permissions; the rest at first use

Setup's Permissions step lists Calendar and Reminders only (`FirstRunPermissions.Item.setup`), with a footnote saying the rest are asked when a task needs them. Mail & Notes and Full Disk Access stay in Settings › Privacy and on the notch permission page.

- `onboarding-2-permissions.png`: `FirstRunSetupView(initialStep: .permissions, qaFixture: true)` (`NotchQAOnboarding`, `HARBOR_NOTCH_QA_ONBOARDING=1`). The two rows show whatever macOS says to the QA binary; nothing is asked.

Brief's quiet rows (`BriefAccessRows`, `NotchQAIdeate.briefRows`, `HARBOR_NOTCH_QA_IDEATE=1`): the real header with Brief selected, `BriefAccessRowsView` on `BriefAccessRowsModel.qaFixture(...)` (fixed rows, reads nothing from this Mac), and one invented sentence under them.

- `brief-rows-allow-mail.png`: "Allow Harbor to read Mail" with Allow…. Its button is the only thing that asks for Mail & Notes Automation. Shown while Automation is undecided, Google isn't covering mail and the Envelope Index can't be read.
- `brief-rows-see-texts.png`: "See your texts" with Allow…, which opens the notch permission page on Full Disk Access. Shown when the live probe says Messages can't be opened.
- `brief-rows-all.png`: all three, the third being "See your mail and notes when they're closed" (Mail and Notes closed, stores unreadable).

Every row has a small x that hides it until tomorrow. Day shows the same rows.
