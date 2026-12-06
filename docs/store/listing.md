# Store listing

Text for App Store Connect › the app › App Information and the version page. Written for the
iPhone app, which is the only app planned for the App Store ([mac-distribution.md](mac-distribution.md)).
Every claim here must stay true of the build being submitted; re-read it against the app before
each submission.

## Name

"Harbor" cannot be used as is:

- an iPhone app named exactly "Harbor" already exists on the App Store (id1519611102, another
  developer), and App Store names must be unique;
- the Linux Foundation lists "Harbor" as a trademark for the CNCF container registry, which is
  software.

The home-screen name (`CFBundleDisplayName`) can stay "Harbor". The store name needs a
distinguishing form, at most 30 characters, for example "Harbor: Private Assistant" or
"Harbor – On-device AI". Before choosing, the owner checks the name in App Store Connect (it is
refused at once if taken) and searches trademark registers (USPTO, EUIPO, CIPO, WIPO) in classes 9
and 42. A different product name altogether is the cleaner option if those searches turn up a
conflict. Store name: `<<OWNER: store name>>`.

## Subtitle (at most 30 characters)

Options, each within the limit:

- `Private AI chat, on your phone`
- `On-device AI, your own keys`
- `Chat with AI on your iPhone`

## Promotional text (at most 170 characters)

> Chat with an AI model that runs on your iPhone, on your own Mac, or with a cloud provider you
> choose. No account. Your chats stay on your phone.

## Description

> Harbor is a private AI assistant. It has no account and no server of its own.
>
> Choose where the model runs:
>
> • iPhone: Google's Gemma 4 E2B runs on the phone. Download it once (about 3.8 GB) and chat
> offline. Needs an iPhone with 8 GB of memory, such as iPhone 15 Pro or later.
> • Cloud: use your own key with OpenRouter, OpenAI or another compatible service. Harbor asks
> before the first message goes to a new service, and asks OpenRouter to use only model hosts that
> do not keep your data.
> • Mac: chat with Harbor running on your own Mac, over your own Tailscale network.
>
> Your chats are saved on your iPhone and left out of backups. Delete a chat by swiping it away.
> Harbor collects nothing: no analytics, no ads, no tracking.
>
> Harbor can be wrong. Check anything important. Harbor is for people 18 and over.
>
> Harbor is open source under the Apache License 2.0.

If Mac mode is hidden in the store build, delete the "Mac" bullet. Do not mention Study, the Mac
app's features, or the browser extensions, which are not store-ready (finding UX-19).

## Keywords (at most 100 characters, comma-separated, no spaces needed)

`ai,assistant,chat,private,offline,on-device,local,llm,gemma,openrouter,byok,privacy`

(83 characters.) Using "gemma" names Google's model, which the app does run; drop it if the owner
prefers to keep trademarks out of keywords.

## URLs and copyright

| Field | Value |
| --- | --- |
| Privacy Policy URL | https://github.com/adjad/Harbor/blob/main/PRIVACY.md |
| Support URL | https://github.com/adjad/Harbor/blob/main/SUPPORT.md |
| Marketing URL (optional) | https://github.com/adjad/Harbor |
| Copyright | `2026 Adi Jain`. The owner decided the holder on 2026-12-05; the Mac app and the iPhone app's `NSHumanReadableCopyright` both say "Copyright © 2026 Adi Jain. Apache License 2.0.", as do NOTICE and the docs. |
| Content rights | The app shows text from model output only. Answer "No, it does not contain, show or access third-party content" for the iPhone app. A Mac app would answer Yes (web pages, news and Canvas). |

## Category and languages

- Primary category: **Productivity**. Secondary (optional): Utilities.
- Language: **English only.** The interface is not localised (finding UX-23).

## Availability by country

App Store Connect › Pricing and Availability. Recommended:

| Storefront | Choice | Why |
| --- | --- | --- |
| China mainland | **Leave out** | Needs an ICP filing and a generative-AI filing, which an individual foreign developer cannot get. |
| South Korea | Leave out until counsel confirms the AI Basic Act duties | The Act asks for advance notice of AI use and labelling of output that leaves the app. EU-01 is decided (a visible line on mail Harbor's model writes, a Mac feature), but the iPhone app's chat output is not labelled beyond "Harbor can be wrong" ([docs/ai-act.md](../ai-act.md)). |
| Brazil | Include, with the adult copy above and the 16+ rating | Harbor is for people 18 and over (decided 2026-12-05); ECA Digital, see [age-rating.md](age-rating.md). **Open (counsel):** whether that is enough, or Brazil should be left out. |
| European Union | Include after declaring trader status | App Store Connect › App Compliance › Digital Services Act. A free, unmonetised app from an individual can defensibly declare "not a trader"; a trader's address, phone and email are published. |
| France | Include for the iPhone app | It uses only iOS encryption, so no French declaration ([export-compliance.md](export-compliance.md)). A Mac App Store build would need the declaration or France left out. |
| Everywhere else | Include | |

Also in Pricing and Availability:

- **Turn off "Make this app available" on Apple silicon Macs.** The Mac has its own Harbor app, and
  the iPhone app's memory rules are not meant for a Mac (finding IOS-19).
- **Turn off Apple Vision Pro** unless the app has been tested there.
- Price: free. No in-app purchases.

## Screenshots

The images in `docs/screenshots/` cannot be used: their sizes are not store sizes, and they were
composited over backgrounds whose source is not recorded (finding LIC-15). Make new ones, from a
build of the submitted version, with invented data only (no real mail, names, calendars or
course pages).

| Device | Required size (pixels, portrait) |
| --- | --- |
| iPhone 6.9" | 1320 × 2868, or 1290 × 2796 |
| iPhone 6.5" (optional if 6.9" is given) | 1284 × 2778, or 1242 × 2688 |
| iPad (only if the app is offered on iPad) | 2064 × 2752, or 2048 × 2732 |
| Mac (only for a Mac App Store app) | 1280 × 800, 1440 × 900, 2560 × 1600 or 2880 × 1800 |

Suggested set: the empty chat with "Harbor can be wrong"; a chat in iPhone mode; Settings › iPhone
with the model download; the cloud consent prompt naming the provider; Settings › About. Mac mode
only if it ships with the build.
