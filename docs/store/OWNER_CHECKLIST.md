# Owner checklist

Everything from the December 2026 release-readiness review that only the owner can do or decide.
Repository changes are not listed here; they were made or handed to their owners. Ids refer to the
review's findings. Order within each group is roughly the order to do them in.

**Decisions of 5 December 2026.** The owner decided: Full access and "Learn from my use" stay on by
default; WhatsApp is left out of release builds; Google verification is being prepared, and Google
data is kept out of the use log (it pauses once Google is linked); Harbor is for people 18 and over; mail Harbor's model writes gets
a visible "Drafted with Harbor, an AI assistant." line (off by default since 10 December 2026, the
person turns it on in Settings); the bundle ids stay `com.harbor.assistant`
and `app.harbor.iphone`; the copyright holder is Adi Jain. The Apple Developer account and the
store name are to be done soon by the owner. Each decision is recorded under its item below.

Legal readings in this folder and in [docs/ai-act.md](../ai-act.md) and
[docs/export-compliance.md](../export-compliance.md) are the project's own, not legal advice. Items
marked **counsel** need a lawyer's answer.

## 1. Apple account, signing and identifiers

- [ ] **Enrol in the Apple Developer Program and sign the GitHub release** (MAS-01, SEC-04, REL-05).
  Why: the public download is ad-hoc signed and its notes tell people to strip quarantine, which
  teaches them to bypass Gatekeeper. Next: follow the Developer ID steps in
  [mac-distribution.md](mac-distribution.md), dry-run on a test tag, then publish with
  `publish: true` only. **2026-12-05:** to be done soon by the owner; unchanged.
- [ ] **Register the iPhone App ID with Increased Memory Limit** (IOS-10). Why: iPhone mode cannot
  load Gemma without it, and nothing can be uploaded without a team and App ID. Next: register the
  bundle id, enable the capability (and extended virtual addressing if device testing needs it),
  create the App Store Connect record, archive with Xcode 26 or later as in
  [ios/docs/app-store.md](../../ios/docs/app-store.md).
- [ ] **Test iPhone mode on a real 8 GB iPhone, and on an iPad** (IOS-07). Why: the on-device model
  has never run on a device; its memory check is arithmetic only. Next: download, load, long chat,
  background and return, memory warning, delete; record peak memory and adjust
  `OnDeviceMemory.gemmaRequired` from the measurement.
- [ ] **Choose the bundle identifiers** (MAS-17, REL-11). Why: `com.harbor.assistant` and
  `app.harbor.iphone` use two unrelated roots, and generic ids may already be registered. They cannot
  change after a store release. **Decided 2026-12-05:** keep `com.harbor.assistant` (Mac) and
  `app.harbor.iphone` (iPhone); nothing in the code changed. Left: register both in Certificates,
  Identifiers & Profiles once the Developer account exists; if either is already taken, change it
  with the first Developer ID build.
- [ ] **Decide the version and build numbering** (REL-10). Why: the Mac app, extension and iPhone app
  number themselves differently, and the Mac build number comes from the commit count. Next: pick
  one marketing version for all apps and a build counter that never resets (CI run number or commit
  count), then ask the build-support owner to generate both from one source.

## 2. App Store Connect

- [ ] **Store name** (IOS-11). Why: "Harbor" is taken on the App Store. Next: pick a distinct name
  per [listing.md](listing.md). **2026-12-05:** to be done soon by the owner; unchanged.
- [ ] **Listing, screenshots, URLs, content rights, accessibility** (GAP-05). Why: none of it existed.
  Next: copy from [listing.md](listing.md); make new screenshots at store sizes with invented data;
  fill in the Accessibility Nutrition Labels only for what was tested (VoiceOver, Larger Text and
  the rest).
- [ ] **App Privacy answers and tracking** (IOS-13, LAW-14). Why: required before submission. Next:
  enter "Data Not Collected" and Tracking "No" per [app-privacy.md](app-privacy.md); confirm with
  Xcode's privacy report on the archive.
- [ ] **Digital Services Act trader status** (IOS-12, EU-03). Why: the EU storefronts stay closed
  until it is declared. Next: App Compliance › Digital Services Act. A free, unmonetised app from an
  individual can defensibly declare "not a trader". A trader's address, phone and email are
  published; use a PO box, a dedicated number and a project email if so. Reassess if Harbor ever
  earns money.
- [ ] **Leave China mainland out** (EU-04, GAP-08). Why: it needs an ICP filing and a generative-AI
  filing that an individual foreign developer cannot get. Next: deselect it in Pricing and
  Availability, for every Harbor app.
- [ ] **Apple silicon Macs and Vision Pro** (IOS-19). Why: the Mac has its own app, and the iPhone
  app's memory rules are not meant for a Mac. Next: turn both off in Pricing and Availability
  unless tested there.
- [ ] **Encryption answers** (EXP-03, EXP-04, EXP-05, EXP-06, EXP-V01). Why: recorded in
  [docs/export-compliance.md](../export-compliance.md). Next: iPhone app — nothing to answer
  (`ITSAppUsesNonExemptEncryption` is `NO`). Mac — only if a store build is made: declare standard
  non-OS encryption (option A) and leave France out or file the French declaration. **Counsel:**
  confirm that no BIS email is needed for the GitHub release and whether an annual
  self-classification report is due for store builds (by 1 February 2027 for 2026 exports).
- [ ] **No alternative EU distribution** (EU-14). Why: it does not avoid the Developer Program or
  notarization. Next: plan the iPhone app through the App Store and TestFlight only.

## 3. Google sign-in

- [ ] **Decide the built-in Google client's future** (LAW-03, FLOW-08, UX-02, REL-16). Why: public
  builds embed a Testing-mode OAuth client asking for restricted Gmail and Drive scopes. Only
  listed test users can sign in, Google shows an "unverified app" warning, and the owner becomes a
  party to the data flow. Options: (A) ship without the built-in client, so everyone uses their own
  (already supported, see [docs/google-cloud-setup.md](../google-cloud-setup.md)), and remove
  `HARBOR_GOOGLE_OAUTH_CLIENT` from the release workflow; (B) complete Google's brand and
  restricted-scope verification, including the security assessment, and move to Production;
  (C) keep Testing mode for a known group only. Next: choose; until B is done, never tell people
  to click past Google's warning, and ship store builds without the client. Ask Google's
  verification team whether a desktop app that keeps data on the device but can forward it to a
  person's chosen AI provider needs the security assessment. **2026-12-05:** the owner is preparing
  option B. The kit is [google-oauth-verification.md](google-oauth-verification.md): identity
  fields, a justification for each of the 11 scopes, the Limited Use statement, a demo-video
  script, the security-assessment question and the submission order. Left: everything under "What
  remains before submitting" in that file, chiefly a verified home-page domain, a support address,
  a decision on the Google tools helper's on-demand write scopes, the video and Google's answer on
  the assessment.
- [ ] **Host the privacy policy where Google and Apple can see it** (UX-01, LAW-01). Why: both
  consent screens need a privacy policy URL. Next: use
  <https://github.com/adjad/Harbor/blob/main/PRIVACY.md> in App Store Connect, with the "Harbor"
  brand matching the app. Google most likely needs the home page, privacy policy and terms on a
  domain the owner verifies, which `github.com` is not; see "The domain problem" in
  [google-oauth-verification.md](google-oauth-verification.md).
- [x] **Keep Google data out of the "Learn from my use" log before verification** (LAW-01). Why:
  the log is on by default and stores tool results verbatim for 90 days, including text read from
  Gmail, Drive and Google Tasks, "so that a future version of Harbor can learn". PRIVACY.md now
  says it stays on the Mac, is never sent and is not used to train any model shared with anyone
  else, and Harbor must be held to that. Google's reviewers may still read the log's stated
  purpose as retaining Workspace data for model training. Decision: exclude Google-sourced tool
  results (the Gmail source, Google Tasks and the Google tools helper's tools) from the log in
  `service/inference/use_log.py` before applying for Google verification, or ship the log off by
  default (FLOW-05). Next: choose, then have the service owner make the change and update the
  Limited Use paragraph in PRIVACY.md. **Done 2026-12-05:** the log stays on by default.
  `service/inference/use_log.py` pauses it for good on a Mac once a Google account is linked (at
  linking, at every read of Google data and at a start-up and before-write check for signs that
  Google is or was linked; the pause is set whether the log is on or off, and while the log is off
  no log line is written). From then on each exchange leaves only a count line with its time,
  ids, model, engine and tool names, from every conversation. Earlier lines are changed the
  first time this version runs: with the pause set, every exchange becomes a count line and the
  rest is deleted; without it no older line is changed at that time. While the pause is set, lines another copy
  of Harbor without this rule adds are blanked to count lines at the next start or when Settings
  is opened. Earlier lines are blanked right away when the pause is set later (by linking
  Google, for example), and those checks retry it if that failed. Limits (a trigger that does not fire; a Mac
  that linked and fully erased Google before this version and left no sign; both pause files lost;
  rewritten files on disk) are stated in PRIVACY.md (Learn from my use, Limited Use), which the
  README, SECURITY.md and the verification kit follow.
- [x] **The use log pauses for good once a Google account is linked** (LAW-01, **owner decision**).
  Why: a finer rule, marking only the conversations that read Google, could not be made leak-free
  in review, because what Harbor learned from Google stays in its memory and rides in later
  prompts. What it costs: a person who links Google gets no log content from any conversation, and
  a Mac upgraded with Google linked has its existing log's content blanked on first run.
  **Decided 2026-12-05:** "Counts only after Google (Recommended)". With a Google account linked
  the log keeps only counts, permanently, and the existing log is blanked on first run. Nothing is
  left for the owner to confirm. One edge to know about: starting the Google tools helper from
  Settings (Google tools › Update settings) without signing in also sets the pause, because the
  helper leaves its folder behind and Harbor cannot tell that folder from an erased sign-in. The
  Settings row says "linked or set up" for that reason.
- [ ] **The Google tools helper** (FLOW-07). Why: connecting Google downloads and runs workspace-mcp
  from PyPI and gives it a temporary copy of the Google sign-in. The README and PRIVACY.md now say
  so. Next: decide whether to keep it, pin it by hash, bundle it, or replace it with Harbor's own
  Google calls (required for any store build). Also decide whether its on-demand write scopes
  (sending Gmail, editing Drive files) are to be verified or refused in builds with the built-in
  client ([google-oauth-verification.md](google-oauth-verification.md), (b)).

## 4. Legal identity, name and copyright

- [ ] **Copyright holder** (LIC-07, REL-12). Why: NOTICE, the Mac app and the docs said "The Harbor
  Authors"; the App Store needs a copyright line. **Decided 2026-12-05:** Adi Jain. Done: NOTICE,
  THIRD_PARTY_NOTICES.md, README, PRIVACY.md, TERMS.md, docs/ai-act.md and
  [listing.md](listing.md) name Adi Jain, and the Mac and iPhone `NSHumanReadableCopyright` read
  "Copyright © 2026 Adi Jain. Apache License 2.0.". Left: enter `2026 Adi Jain` as the copyright
  in App Store Connect when the app record exists.
- [ ] **Trademark search for "Harbor"** (LIC-12). Why: the Linux Foundation lists Harbor as a
  trademark for container-registry software. Next: search USPTO, EUIPO, CIPO and WIPO in classes 9
  and 42; consider a distinct product or store name.
- [ ] **Contributions** (LIC-08). Why: CONTRIBUTING.md now says contributions come in under
  Apache-2.0 (section 5). Next: decide whether to add a DCO sign-off check, or a CLA if the owner
  may ever relicense or sell a store build under other terms.
- [ ] **A private contact address for privacy requests** (LAW-15). Why: PRIVACY.md names the
  maintainer (GitHub account `adjad`) as the holder of the Google test-user list, and GDPR-style
  transparency and Google's verification expect a non-public way to make a privacy request. Today
  the only channels are public issues and, once enabled, GitHub's private reporting (section 11).
  Next: set up a project address (not a personal one) for privacy requests, add it to the Contact
  section of PRIVACY.md and to Google's OAuth consent screen.
- [ ] **Terms and liability** (LAW-11). Why: [TERMS.md](../../TERMS.md) now exists. **Counsel:**
  whether free App Store distribution of a data-free app is "commercial activity" under the EU
  Product Liability Directive for releases after 9 December 2026.

## 5. Product decisions

- [x] **Full access on by default** (SEC-03). Why: with Full access on, a model reading untrusted
  mail and web pages can run changing shell commands without a card. Next: decide whether to ship
  Full access off, as an explicit opt-in with a warning. **Decided 2026-12-05:** it stays on by
  default. Setup's How to use step now says so: "Full access starts on: Harbor runs commands and
  changes files on this Mac without asking you first. It still asks before it sends mail or
  messages as you. Turn it off in Settings › Privacy › What Harbor may do." README, PRIVACY.md,
  SECURITY.md and TERMS.md say it is on, what it does and where to turn it off.
- [x] **"Learn from my use" on by default** (FLOW-05). Why: it keeps a 90-day log of requests and
  what Harbor read to answer, including other people's mail and messages, for future tuning. The
  README and PRIVACY.md describe it. Next: decide the default; if it stays on, say so in setup.
  **Decided 2026-12-05:** it stays on by default, and what Harbor reads from Google is kept out
  of it, by pausing it once Google is linked (section 3, LAW-01, with its limits). Setup's How to use step already said it starts on, what it keeps, for how long and
  where to turn it off; README, PRIVACY.md, SECURITY.md and TERMS.md say the same.
- [ ] **Codex task monitor** (REL-15). Why: it ships, and is now described in SECURITY.md. Next:
  decide whether the public build keeps it, and whether off by default.
- [ ] **Third-party data services** (LIC-11). Why: weather and map results need attribution
  (Open-Meteo CC BY 4.0, OpenStreetMap contributors); Nominatim, Overpass and OSRM public servers
  do not allow distributed apps without an off switch; the Yahoo quote lookup and DuckDuckGo and
  Google News scraping sit outside those services' terms. Next: decide per service: attribute,
  switch to a user's own key or endpoint, or remove; turn scraping off in any store build.
- [ ] **Mac mode on the iPhone** (IOS-05, UX-10). Why: pairing needs a command on the Mac from a
  source checkout, which store users and App Review cannot do. Next: ship a "Pair iPhone" screen
  in the Mac app first, or hide Mac mode in the store build.
- [ ] **Safety in open-ended chat** (IOS-09). Why: the iPhone app has a report action and an
  accuracy line, but no content filter. Next: choose the age rating with that in mind
  ([age-rating.md](age-rating.md)); consider limiting the custom cloud endpoint.
- [ ] **Crisis referral** (EU-10). Why: California SB 243 probably does not apply, but a fixed
  crisis-referral reply in Ask, Ideate and the iPhone chat is a cheap hedge. Next: decide.
- [ ] **Plain-HTTP exception for Tailscale on iPhone** (SEC-12). Why: the iPhone app allows plain
  HTTP to `*.ts.net` and local networks. Next: keep it with the review-notes justification
  ([review-notes.md](review-notes.md)), or serve the gateway over HTTPS with the node's Tailscale
  certificate and drop the exception.
- [ ] **Former names** (PII-06, REL-14). Why: the model id `Neo-Arid/Gemma-Wisp`, the data folder
  `~/.moe` and a few strings keep old project names. Changing the id or folder breaks installs.
  Next: keep them (now explained in the docs) or publish a Harbor-named model repo with an alias.
- [ ] **Data export** (UX-22). Why: there is no "Export my data" in Settings; PRIVACY.md says where
  the data lives. Next: decide whether to add one.
- [ ] **Languages** (UX-23). Why: the interface is English-only and not ready for translation. Next:
  list the stores as English-only; move copy into String Catalogs before any translation.
- [ ] **Updater for the GitHub app** (MAS-16). Next: see [mac-distribution.md](mac-distribution.md).
- [ ] **Browser extensions** (UX-19). Why: neither is store-ready. Next: do not submit or advertise
  them until each has a real manifest, minimum permissions and its own privacy disclosure.

## 6. Minimum age

- [x] **Decide who Harbor is for** (LAW-06, UX-07, EU-05, EU-06, EU-07, GAP-09). Why: Study's cloud
  providers set 18 as a minimum (Gemini's terms also bar apps likely to be used by under-18s),
  Study offers a "High school" choice, and Brazil's ECA Digital applies to services likely used by
  minors. Next: choose an option in [age-rating.md](age-rating.md); then make the rating, the
  listing, README, PRIVACY.md and the Study card agree, and have the "High school" choice reworded.
  **Decided 2026-12-05:** option 1, Harbor is for people 18 and over; the App Store rating stays
  16+. Done: setup's first screen says "Harbor is for people 18 and over.", the Study card and
  TERMS.md (a new "Who can use Harbor" clause), PRIVACY.md, README, the listing, app-privacy.md,
  review-notes.md and age-rating.md agree, and setup no longer offers "High school" (a saved
  choice still reads back). The rating itself is entered with the rest of App Store Connect
  (section 2).
- [ ] **US app-store age laws** (LAW-12, LAW-V01). Why: Texas SB 2420 and the Utah and Louisiana laws
  put duties on iPhone developers; California AB 1043 asks apps to request the operating system's
  age signal from 1 January 2027, possibly including the GitHub Mac app. **Counsel:** confirm the
  duties for a free app with no accounts. Likely work: request Apple's Declared Age Range on first
  launch, keep it on the device, and hide Study's cloud providers for an under-18 range.

## 7. Marking AI-written output

- [ ] **Decide on machine-readable marking** (EU-01, GAP-01). Why: the EU AI Act's Art. 50(2) asks
  for machine-readable marking of AI-generated text where feasible; mail and messages Harbor
  drafts carry none. Options are in [docs/ai-act.md](../ai-act.md): mark where feasible (Slack
  metadata, files, exports), block or record the Google helper's Gmail send, add a visible
  "Drafted with Harbor" line. **Counsel:** whether free distribution is "placing on the market",
  and whether approved, edited drafts fall under the assistive-editing exception. **Decided
  2026-12-05:** the visible line. Mail Harbor's model writes (Ask sends, replies, drafts and forward
  notes, the Brief reply composer, "Reply drafted" cards) ends with "Drafted with Harbor, an AI assistant.",
  switch in Settings › Advanced › Replies › Mark mail drafted by Harbor; **off by default since
  2026-12-10** (owner), the switch provides it on request. Since 2026-12-06 the line also goes under Gmail the model writes through
  the Google tools helper and under workflow reports sent by email. Left: the two counsel
  questions; machine-readable marking where feasible. The unmarked paths are listed in
  [docs/ai-act.md](../ai-act.md).
- [ ] **South Korea** (EU-12, GAP-10). Why: the AI Basic Act asks for advance notice and labelling of
  output that leaves the service. Next: leave Korea out of store availability until the marking
  decision, or rely on a first-run notice plus that marking. **2026-12-05:** the marking decision
  covers mail only; keep Korea out until counsel confirms what the iPhone app would need.
- [ ] **Commercial use triggers** (EU-11). Why: the Cyber Resilience Act and Product Liability
  Directive start to apply if Harbor is ever monetised (paid app, in-app purchase, ads, paid
  support). Next: no action while free; revisit before any of those.
- [ ] **Recorded "does not apply" readings** (EU-15, GAP-11, EU-16). Why: the UK Online Safety Act,
  other US state AI laws and other countries do not reach Harbor as built. Next: revisit if a hosted
  service, hosted bot, image or voice generation, or consequential decisions are ever added.

## 8. Mac App Store edition

- [ ] **Decide: GitHub only, or also a reduced store edition** (MAS-13, MAS-07, MAS-08, MAS-09,
  MAS-10, MAS-11, MAS-14, MAS-V01, LIC-01). Why: the Mac app cannot run in the App Sandbox as built,
  and its engine contains GPL packages. Next: recommended is GitHub only, notarized; the full list
  and what a store edition would need are in [mac-distribution.md](mac-distribution.md).

## 9. Models and their licences

- [ ] **Licence files on the published models** (LIC-09). Why: the Gemma Harbor and Mellum repos on
  Hugging Face have no LICENSE file. Next: add the Apache-2.0 LICENSE (and the Gemma terms notice
  where it applies) and `base_model` to both model cards, remove `oq_imatrix_report.json` from the
  Mellum repo, and link [docs/training/AB2013.md](../training/AB2013.md) from the Gemma Harbor card.
  Fill the "Owner to confirm" gaps in that page; Mellum R1 has no training records, so remove it
  from the default list until it does.
- [ ] **"Gemma" in model names** (LIC-10). Why: "Gemma" is Google's trademark, and "Gemma Harbor"
  co-brands it. Next: decide whether to rename to origin wording, for example "Harbor model (based
  on Gemma 4 E4B)". NOTICE already states the trademark.

## 10. Study

- [ ] **School and Instructure rules** (LAW-09). Why: Study reads Canvas through the person's own
  browser; a school's AI rules or Instructure's terms may forbid that. The docs now tell people to
  check them, but the app's consent does not yet. **Counsel:** whether reading through the
  person's own signed-in browser counts as scraping under Instructure's acceptable-use policy.

## 11. GitHub settings

- [ ] **Turn on private vulnerability reporting** (REL-09, REL-V01). Why: SECURITY.md sends
  reporters there and it is off. Next: Settings › Code security › Private vulnerability reporting ›
  Enable; check it shows as enabled.
- [ ] **Protect `main` and release tags** (REL-06). Why: nothing enforces the required checks. Next:
  a ruleset on `main` requiring a pull request and the "Verified macOS artifact" and "Regression
  gate" checks, blocking force-push and deletion; a tag ruleset limiting `v*` to the maintainer.
- [ ] **Create the `release` and `release-ad-hoc` environments with reviewers** (REL-09). Next: see
  [mac-distribution.md](mac-distribution.md), step 4.
- [ ] **Fix the latest release page** (REL-01). Why: v0.1.10's page was titled "Harbor 0.1.0" with
  wrong headings. Next: edit the title and body to match `docs/releases/0.1.10.md`; before each
  release, compare the page with its notes file. **2026-12-05:** at the owner's request the page
  was retitled "Harbor 0.2.0", while the tag is still `v0.1.10` and the app still says 0.1.10.
  Left: the owner compares the page's title and body with `docs/releases/0.1.10.md` and decides
  which version the page should name.
  **2026-12-06:** the next release is 0.2.1, so the app version, the `v0.2.1` tag and the page
  title agree again; the 0.1.10 page keeps its "Harbor 0.2.0" title unless the owner changes it.
- [ ] **Tidy older release pages** (REL-17). Next: mark `v0.1.8-dev.93` as a pre-release (or delete
  it); remove the stray 0.1.6 Intel ZIP from the 0.1.5 release.
- [ ] **Immutable releases** (GAP-14). Why: tags and assets can still be replaced. Next: after
  REL-01, turn on Settings › General › Releases › release immutability.
- [ ] **Code of conduct reports** (CODE_OF_CONDUCT.md). Next: make sure "Report content" reaches
  the owner, and that someone reads the issue tracker.

## 12. Local clones and history

- [ ] **Do not push local-only branches** (PII-01, PII-02, PII-10). Why: some local commits carry a
  machine-derived author email or absolute home-folder paths, and a backup branch holds history from
  before the clean-up. Next: never `git push --all` or `--mirror`; push named branches and tags
  only. Before any push, `git log <ref> --not --remotes --format='%ae' | sort -u` must show only
  no-reply addresses. Rewrite or abandon those local branches; delete the backup branch when sure.
- [ ] **Internal notes in the public repo** (PII-08). Why: agent briefs, plans and hand-off notes are
  tracked. The plans now carry a "Working notes" banner. Next: keep them as engineering history or
  move them to a private repo (moving does not remove them from history).
- [ ] **Commit authorship** (PII-09). Why: commits show the owner's real name with a no-reply email.
  Next: nothing, unless a pseudonym is wanted, which needs a history rewrite (not recommended).

## 13. Connected apps, the meeting bot and Linux

From the audit of code merged just before this review (ids NEW-…). The docs now describe each
item truthfully; the items below are what remains. Items marked **repo change** are open work for
the service or app owners, listed here so they are not lost.

- [x] **WhatsApp: ship it, change it or leave it out** (NEW-01). Why: Harbor reads WhatsApp's
  private message store and sends by pressing Return in the WhatsApp app through Accessibility.
  WhatsApp's terms restrict automated access, reverse engineering and automated messaging, and
  its FAQ says automated messaging can get an account banned. Apple's guideline 5.2.2 needs a
  service's terms to permit the access, so no Mac App Store build can include it. README,
  PRIVACY.md, TERMS.md and docs/platforms.md now say plainly that this is unofficial access and
  the account could be restricted; Settings › Apps now shows the same warning. Options: (A) leave WhatsApp out of
  release builds; (B) ship it as an experimental opt-in whose Settings copy warns about the
  account; (C) keep reading only and drop the automatic Return, so the person presses Send in
  WhatsApp. Next: choose before any public release that includes it; keep it out of any store
  build either way. **Decided 2026-12-05:** option A. The project could not show that the
  connection keeps within WhatsApp's Terms of Service ("Acceptable Use Of Our Services" bars
  "auto-messaging", which the send most likely is; the store read is not expressly barred and not
  authorised; the project's reading, not legal advice). Done: every packaged build leaves WhatsApp
  out unless built with `--with-whatsapp`, which only `preview` and an uncommitted `all
  --allow-dirty` accept; the release commands refuse it. An off build never starts the reader or
  sender, offers WhatsApp nowhere, and erases Harbor's copy of WhatsApp chats an earlier build
  kept. README, PRIVACY.md, TERMS.md, SECURITY.md, docs/platforms.md ("Build switch"),
  docs/ai-act.md, [mac-distribution.md](mac-distribution.md) and [app-privacy.md](app-privacy.md)
  say so. A builder who turns it on does so against that reading and at their own account's risk.
  A design that most likely complies (no store read; WhatsApp's click-to-chat link fills the
  message and the person presses Send) is possible later.
- [x] **WhatsApp was never checked on a real install** (NEW-07). Why: docs/platforms.md lists the
  store path, tables, dates, media types, link handling and Accessibility layout as "assumed, not
  verified", yet the app starts the reader and offers Turn on with no build flag. Next: run the
  checks in docs/platforms.md ("Assumed, not verified on a real install") on a Mac with WhatsApp and
  record the result there, or have the app owner hide WhatsApp behind a build flag until then.
  **Done 2026-12-05:** WhatsApp is behind the `--with-whatsapp` build flag and off in every
  packaged build (NEW-01). The checks are needed only if a build with it is ever offered.
- [ ] **Other people's chat messages and cloud models** (NEW-04, NEW-11). Why: when a cloud model
  handles a task, messages Harbor read from Slack and Discord (and WhatsApp, in a build with it)
  go to that provider with only known names, email addresses, phone numbers and card-like numbers
  masked; the people who wrote them never agreed, and Discord's Developer Terms
  limit sharing API data with third parties. README and PRIVACY.md now say so, and docs/platforms.md
  and TERMS.md tell the user about Slack admin permission and Discord's Developer Terms; Settings ›
  Apps now says this too, and its setup steps mention Slack admin permission and Discord's
  Developer Terms. Next: decide whether chat messages stay on the local model (refused or masked
  when a cloud model would get them) or keep being sent with the notice that is there now.
- [ ] **Slack and Discord tokens readable by any program running as you** (NEW-02, **repo
  change**). Why: the `com.harbor.platforms` Keychain items trust `/usr/bin/security`, so any
  process running as the user can read the Slack user token (which reads and posts as the user)
  or the Discord bot token without a prompt. SECURITY.md and docs/platforms.md say so; Settings
  shows only "Saved in your Keychain." Next: have the app read the tokens and pass them to the
  service in the existing credential pipe, then drop the `/usr/bin/security` trust; until then,
  say in the token row that other software running as you can read it.
- [ ] **Sign the Linux package before publishing it** (NEW-09). Why: the Linux workflow uploads the
  tarball with its own `.sha256` in the same download, with no signature or build provenance, and
  linux/README.md gives no way to check it. Next: before any Linux release, add a release job that
  runs `actions/attest-build-provenance` (or signs with a published key), put the checksum on the
  release page, and document `sha256sum -c` and attestation checking in linux/README.md.
- [ ] **WhatsApp keeps every chat's phone number and name** (NEW-12, **repo change**; only in a
  build with WhatsApp turned on, since 2026-12-05). Why: the
  reader posts the full chat list on every read, and `~/.moe/platforms/selection.json` keeps up to
  2,000 chats' ids (`<number>@s.whatsapp.net`) and names until Disconnect, even if no chat is ever
  picked. PRIVACY.md now says so. Next: keep the full list in memory for the picker and save only
  the picked chats, or save names without numbers for the rest.
- [ ] **A stranger's chosen name appears in your notifications** (NEW-13, **repo change**, partly
  done). Why: the meeting bot's notifications to the owner quote text the asker chose. The display
  name is now cut to 20 characters, stripped to letters, digits and a few marks, and shown as
  "not verified" after the user id. The server or workspace name (up to 40 characters, chosen by
  whoever owns that server) is still quoted. Next: show only ids in notifications and the names
  only inside Settings › Apps, or leave it as it is now.
- [ ] **Warn when a Discord bot is public** (NEW-03, **repo change**). Why: a public bot can be
  added to any server by anyone, and then strangers can message "People can ask Harbor". The setup
  steps and docs/platforms.md now say to turn Public Bot off; nothing checks it. Next: read
  `bot_public` from Discord's `/applications/@me` when the bot connects and warn in Settings › Apps
  when it is on.
- [ ] **Chat messages stay in the Learn from my use log after Disconnect** (NEW-05, **repo
  change**). Why: when the log is on, what Harbor read from a connected app to answer a question is
  kept in that day's log for up to 90 days, and Disconnect & erase does not touch it. PRIVACY.md and
  the Disconnect question say so. Next: leave chat-read results out of the log, or erase them on
  Disconnect. **2026-12-05:** once a Google account is linked, the log keeps no content at all
  (section 3); without one, Slack and Discord results are still kept.
- [ ] **One erase for everything the bot kept** (NEW-06, **repo change**). Why: "People can ask
  Harbor" keeps its people list, its 30-day question log, notes and bookings in its own folder,
  and Disconnect & erase leaves them (the Disconnect question says so). Next: offer one "Erase
  everything the bot kept" action when the bot is turned off or its app is disconnected.
- [ ] **Berkeley DB comes with the Linux package's Python** (from NEW-08, your decision). Why:
  NEW-08's two gaps are closed. The package carries llama.cpp's JSON library licence, and a Linux
  set of the CPython library licences: the 17 texts the Linux interpreter (CPython 3.13.18,
  python-build-standalone 20261201) names, in `linux/packaging/python-licenses/`, taken unchanged
  from that release's `pgo+lto-full` archives for both architectures and pinned by SHA-256. A new
  engine tag or Python release stops the build until its files are taken again. That set shows
  that the interpreter's `_dbm` module is built with Berkeley DB 6.0.19, under the Sleepycat
  licence, which asks that every copy come with information on how to get the complete source of
  Berkeley DB and of the software that uses it. The package's notices carry the licence and give
  the address of each source (Berkeley DB, CPython, python-build-standalone and Harbor at the
  built commit). Harbor's own code does not import `dbm`, and a test keeps it so. Next: decide
  whether that notice is enough for you, or whether the Linux package should leave `_dbm` out
  (Python then falls back to its other database modules), before any Linux release.
- [ ] **No licence check for the Python packages in the Linux package** (from NEW-08, **repo
  change**). Why: the package keeps every installed package's dist-info folder, where a wheel's
  licence files are, but no build step checks that each one has a licence file or reviews
  copyleft ones, as the Mac build's licence gate does for its runtime. Some of these wheels
  bundle compiled libraries. Next: run the same gate over
  `build-support/requirements-linux-runtime.lock` in the Linux build before any Linux release.

## 14. Pointers for reviewers

- [ ] **Store-review pointers** (REL-20). The Mac app has no App Sandbox entitlement; the iPhone app's
  network exception and memory entitlement are justified in [review-notes.md](review-notes.md); its
  privacy manifest and icon are in `ios/App/`. Next: nothing beyond the items above.
