# Age rating and minimum age

App Store Connect › the app › App Information › Age Rating. Apple's tiers are 4+, 9+, 13+, 16+ and
18+ (there is no 17+ any more). Apple asks developers to weigh AI assistant and chatbot features
when answering. The questionnaire's wording changes; check each answer against the live form and
Apple's "Age ratings values and definitions" page before submitting.

## Decision (owner, 5 December 2026)

**Harbor is for people 18 and over** (option 1 below). **The App Store rating stays 16+.** Why:

- the Gemini API's terms, one of the two providers Study offers, require users to be 18 or older
  and bar apps aimed at, or likely to be used by, people under 18; other providers set their own
  ages;
- an adult audience keeps Harbor outside the rules for children's data (COPPA, GDPR's rules for
  children) and gives the plainest record under Brazil's ECA Digital;
- 16+ is what the content questions call for (below); an 18+ rating would add Apple's
  adult-confirmation download gate in Brazil, Australia and Singapore for no gain, since Harbor
  asks no age either way.

What changed to match:

- First-run setup shows "Harbor is for people 18 and over." under the privacy policy link on its
  first screen.
- The Study key card says "Harbor is for people 18 and over. Each cloud provider also sets its own
  minimum age; for the Gemini API it is 18." (`StudyText.providerAge`).
- Setup's "What do you do" question no longer offers "High school" under Student; it offers
  "College" and "Grad school or research". A "High school" answer saved before still reads back
  (its saved value, `student.highschool`, is unchanged), so nobody's choice is lost.
- [TERMS.md](../../TERMS.md) ("Who can use Harbor"), [PRIVACY.md](../../PRIVACY.md) ("Children"),
  the README, [listing.md](listing.md), [app-privacy.md](app-privacy.md),
  [review-notes.md](review-notes.md), [docs/STUDY_TAB.md](../STUDY_TAB.md) and
  [docs/inference-providers.md](../inference-providers.md) say the same.

Harbor does not check age. The age laws below still need counsel's answer.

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
  screenshots. The "High school" choice is no longer offered (see the decision above); keep Study
  out of iPhone store copy anyway, since the iPhone app has no Study.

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

## Minimum age: the options the owner weighed

The owner chose option 1 on 5 December 2026 (see the decision at the top). The record of what was
weighed:

- Harbor has no accounts and asks no age. It is a productivity tool, not designed for children
  ([PRIVACY.md](../../PRIVACY.md), "Children").
- **Providers set their own minimum ages.** Google's Gemini API terms require users to be 18 or
  older and bar apps likely to be used by people under 18. Study's other choice, OpenRouter, has
  its own terms; read them.
- Study reads Canvas, which schools use from primary school to university, and setup offered a
  "High school" choice.

Options:

1. **Harbor is for adults (18+ in the listing, PRIVACY.md and the Study card).** Simplest against
   provider terms and the Brazil and age-assurance rules below. Rate 16+ or 18+ (see above). Reword
   the "High school" choice. **Chosen**, with a 16+ rating; "High school" is no longer offered.
2. **Harbor is for 16 and over, Study's cloud features for adults.** Rate 16+, keep the provider-age
   line on the Study card, and add Apple's age-range signal (below) so Study's cloud providers can
   be hidden for a younger range.
3. **Harbor targets school-age students.** Not recommended without removing Gemini from Study, a
   COPPA and GDPR-K review, and the age-assurance work below.

The choice is recorded in [OWNER_CHECKLIST.md](OWNER_CHECKLIST.md) (section 6).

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
  minors, and does not accept self-declared age alone. With adult-aimed copy, the 18-and-over
  statement and a 16+ rating, the record is that Harbor is not likely to be used by minors.
  **Counsel:** confirm; otherwise leave Brazil out of availability.
- **South Korea.** No age rule specific to Harbor; see [listing.md](listing.md) for the AI Basic
  Act and the Korea storefront.
- **Australia, Brazil, Singapore.** Apple's adult-confirmation gate applies to 18+ apps only.
