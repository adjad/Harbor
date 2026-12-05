# Age rating and minimum age

App Store Connect › the app › App Information › Age Rating. Apple's tiers are 4+, 9+, 13+, 16+ and
18+ (there is no 17+ any more). Apple asks developers to weigh AI assistant and chatbot features
when answering. The questionnaire's wording changes; check each answer against the live form and
Apple's "Age ratings values and definitions" page before submitting.

## Recommendation

- **Rate the iPhone app 16+.** Its chat is open-ended. iPhone mode runs an unfiltered on-device
  model, and Cloud mode can point at any OpenAI-compatible service the person chooses, so Harbor
  cannot bound what the model says. Medical and health questions will come up.
- **A Mac App Store app, if one is ever made, would also be 16+**, for the same reasons plus web
  lookups that show text from web pages.
- **Choose 18+ only on purpose.** Since 24 February 2026 Apple asks people in Brazil, Australia and
  Singapore to confirm they are adults before downloading an 18+ app. That is a real cost for a
  free tool; take it only if the owner decides Harbor is for adults only (below).
- **Write store copy for adults.** No "for students", "high school" or "K-12" in the listing or
  screenshots. The Mac app's Study tab currently offers a "High school" choice; until that is
  reworded, keep Study out of iPhone store copy (the iPhone app has no Study anyway).

## Questionnaire answers for the iPhone app

| Question (2026 form) | Answer | Why |
| --- | --- | --- |
| Parental controls | No | The app has none. |
| Age assurance | No | The app does not check age today (see "Age laws" below). |
| Unrestricted web access | No | The app has no browser and fetches no web pages. Cloud mode calls one API address the person sets. |
| User-generated content | No | Nothing a person writes is shared with anyone else. |
| Messaging and chat | No | There is no person-to-person chat. The chat is with the model only. |
| Advertising | No | None. |
| Profanity or crude humour | Infrequent / mild | An unfiltered model can produce it if asked. |
| Horror or fear themes | Infrequent / mild | Same reason. |
| Alcohol, tobacco or drug use or references | Infrequent / mild | Same reason. |
| Mature or suggestive themes | Infrequent / mild | Same reason. |
| Medical or treatment information | Infrequent | People ask assistants health questions; Harbor is not built for it and says it can be wrong. |
| Health or wellness topics | Yes | Same reason. |
| Sexual content or nudity | None | Not intended; no images. If the owner judges the unfiltered model or arbitrary cloud models make this "infrequent", answer so. |
| Graphic violence, realistic violence, cartoon violence | None | Text only, not intended. |
| Gambling, simulated gambling, contests, loot boxes | None | None. |
| Is the app a companion or romantic chatbot? | No | It is a productivity assistant ([docs/ai-act.md](../ai-act.md), SB 243 line). |

## Differences for a Mac App Store app

- **Unrestricted web access: answer Yes, conservatively.** Harbor searches the web and fetches pages
  on its own, and shows what it found. It is not a browser, but the answer that avoids a dispute
  is Yes, which alone means 16+.
- **Messaging and chat: No.** Harbor sends mail and messages only as drafts the person approves,
  through the person's own apps.
- The rest matches the iPhone app.

## Minimum age: the owner's decision

Facts that bear on it:

- Harbor has no accounts and asks no age. It is a productivity tool, not designed for children
  ([PRIVACY.md](../../PRIVACY.md), "Children").
- **Providers set their own minimum ages.** Google's Gemini API terms require users to be 18 or
  older and bar apps likely to be used by people under 18. Study's other choice, OpenRouter, has
  its own terms; read them. Harbor's own text says "Each cloud provider sets its own minimum age.
  For the Gemini API it is 18."
- Study reads Canvas, which schools use from primary school to university, and offers a "High
  school" choice.

Options:

1. **Harbor is for adults (18+ in the listing, PRIVACY.md and the Study card).** Simplest against
   provider terms and the Brazil and age-assurance rules below. Rate 16+ or 18+ (see above). Reword
   the "High school" choice.
2. **Harbor is for 16 and over, Study's cloud features for adults.** Rate 16+, keep the provider-age
   line on the Study card, and add Apple's age-range signal (below) so Study's cloud providers can
   be hidden for a younger range.
3. **Harbor targets school-age students.** Not recommended without removing Gemini from Study, a
   COPPA and GDPR-K review, and the age-assurance work below.

Record the choice in [OWNER_CHECKLIST.md](OWNER_CHECKLIST.md) and make README, PRIVACY.md, the
listing and the rating agree.

## Age laws that bear on the choice

The project's reading, not legal advice. Counsel should confirm before the first App Store
release.

- **Texas SB 2420, and the Utah and Louisiana app-store laws.** Put duties on app developers in
  those states, including using the store's age signal and parental-consent flow for minors and for
  significant changes. Apple's Declared Age Range API (iOS 26) and PermissionKit are the expected
  route. Harbor does not use them yet. Courts have challenged parts of these laws; check their
  status at submission.
- **California Digital Age Assurance Act (AB 1043), from 1 January 2027.** Developers must request
  the operating system's age signal when an app is downloaded and launched, and use it. It may
  reach both the iPhone app and the Mac app, including the GitHub download. Likely change: request
  the signal on first launch, keep it only on the device, never send it, and hide Study's cloud
  providers for an under-18 range. Owner and counsel to confirm the duties for a free app with no
  accounts, and any amendment, before that date.
- **Brazil, ECA Digital (in force 17 March 2026).** Applies to services likely to be used by
  minors, and does not accept self-declared age alone. With adult-aimed copy and 16+ or 18+, the
  record is that Harbor is not likely to be used by minors. Otherwise leave Brazil out of
  availability.
- **South Korea.** No age rule specific to Harbor; see [listing.md](listing.md) for the AI Basic
  Act and the Korea storefront.
- **Australia, Brazil, Singapore.** Apple's adult-confirmation gate applies to 18+ apps only.
