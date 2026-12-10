# Harbor, the EU AI Act and other AI and online laws

The project's own reading of where Harbor stands under the EU AI Act and related laws, recorded so
later changes stay consistent. It is not legal advice. Open questions for the owner or counsel are
marked **Open**. Last reviewed: 5 December 2026, against `main` after commit `cad4356` with the
owner's decisions of that day (minimum age 18, the drafted-mail line, WhatsApp out of release
builds).

## Intended purpose

Harbor is a personal productivity assistant for one adult (18 and over) on their own Mac (and,
unreleased, their iPhone). It reads that person's mail, messages, calendar, reminders, notes and files on the device;
answers their questions; drafts mail, texts and documents for them to review; keeps track of what
needs them today; makes self-study material from their own coursework; and takes notes in meetings
they start. Anything it sends as the person, and any calendar change it makes from Ask, waits for
the person's approval. Under Full access, which is on by default, commands, file changes and
single-file deletes run without asking; deleting a folder or many files at once still asks. With
"Let Harbor act for me" on (off by default), it adds events and reminders by itself, each with an
Undo. The Slack and Discord bot, if the owner turns meetings on, books meetings for people the
owner lets book without asking, and cancels or moves a meeting it booked when that person confirms
(`service/delegate/actions.py`).

**Not intended for, and not designed or tested for:**

- grading, admission, proctoring or any decision about a student by a school or other institution
  (Study's quizzes are self-study and self-scored);
- hiring, managing or evaluating workers;
- credit, insurance, benefits, housing or any other decision about a person's access to services;
- recognising emotions, or identifying or categorising people from biometric data (meeting notes
  write down words; they do not identify speakers or read emotion);
- law enforcement, migration, justice or critical infrastructure;
- companionship or emotional support, or use by children (Harbor is for people 18 and over; setup
  and [TERMS.md](../TERMS.md) say so);
- emergencies, or medical, legal or financial advice.

## Roles

- **Provider.** Adi Jain develops Harbor and publishes it free of charge on GitHub. **Open:**
  whether free, non-commercial distribution by the project counts as placing an AI system "on the
  market" or "into service" (Art. 3(9)-(11)). Distribution on the App Store in the EU would make
  that more likely. This page assumes it does, which is the cautious reading.
- **Deployer.** The person using Harbor. Use for purely personal, non-professional purposes falls
  outside the deployer duties (Art. 2(10)). Someone using Harbor at work is a deployer and should
  check their employer's rules.
- **Not a general-purpose AI model provider.** Harbor runs other people's models (Gemma 4 and
  others). Its own tuned model, Gemma Harbor, is a LoRA fine-tune of Gemma 4 E4B whose training run was
  estimated at about 98 million tokens before it started (2,126 steps; the released adapter is from
  step 1,800; [training/AB2013.md](training/AB2013.md)). That is far below one third of the compute
  used to train the original model, which is the Commission's threshold for a modifier to become a
  model provider.

## Not high-risk

None of Harbor's intended uses is listed in Annex III, and Harbor is not a safety component of a
product covered by Annex I. Study is the closest: it is self-study for the student, with no
institution in the loop, and Harbor never submits, posts or types on school sites. The Annex III
obligations apply from 2 December 2027; nothing in the list above should be added to Harbor
without revisiting this page.

## No prohibited practices

Harbor does none of the practices in Art. 5: no manipulative or deceptive techniques, no
exploitation of vulnerabilities, no social scoring, no predicting crimes from profiling, no
building face databases by scraping, no emotion recognition at work or in education, no biometric
categorisation, no real-time remote biometric identification.

## Article 50: telling people about AI

**50(1), people interacting with Harbor.** Harbor is presented throughout as an AI assistant, so the
person using it knows. In addition:

- the chat window and the iPhone chat say "Harbor can be wrong. Check anything important."
  (the Mac line also says whether the model runs on the Mac or a cloud provider);
- Study materials carry "AI-made from your course pages. Check it against your materials.";
- the Meet tab says where audio and transcripts go;
- the README and [TERMS.md](../TERMS.md) say Harbor uses AI and can be wrong;
- mail Harbor's model wrote can end with "Drafted with Harbor, an AI assistant." (off by default
  since 0.2.2, the person turns it on; see 50(2) below); when it is on, the people who receive the
  mail are told too, and when it is off they are not (see the open counsel question under 50(2));
- the Slack and Discord bot ("People can ask Harbor") answers other people only with fixed
  sentences (`service/delegate/kinds.py`). Its help and fallback replies say "I'm Harbor, {name}'s
  automated assistant", people the owner has not allowed get "I'm an automated assistant …", and it
  posts through its own bot account, which Slack and Discord mark as an app. **Open:** its ordinary
  answers ("Sam is free right now") do not say that it is automated; adding that line to the first
  reply each person receives would close the gap.

**50(2), marking AI-generated text.** Providers of systems that generate text must mark the output
in a machine-readable way, as far as technically feasible. The obligation has applied since
2 August 2026. **Open (counsel):** whether any transitional period applies to systems already on
the market, and until when; this page does not rely on one.
Exceptions cover an assistive function for standard editing and output that does not
substantially alter what the person wrote. Feasibility record, path by path:

| Output that leaves Harbor | How it is sent | Machine-readable marking feasible? | Today |
| --- | --- | --- | --- |
| Mail the model wrote in Ask (`send_email`, `reply_to_email`, `draft_email`, `schedule_send` to email), and the note the model writes above a forwarded mail (`forward_email`'s `note`); `service/mail_mark.py` `mail_field` decides which calls carry it | AppleScript `outgoing message` (`OutboundSender.swift`, `MailReplyScript.swift`) | No. Mail's scripting sets subject and content only; it cannot add headers. | Visible line "Drafted with Harbor, an AI assistant." under the body or forward note, added before the approval card (`service/agent/loop.py`, `service/mail_mark.py`); the forwarded original is never changed; off by default since 0.2.2, added when the person turns it on |
| The Brief reply composer's draft | Same as above, after the person edits it | No, as above | Visible line, added to the model's draft (`service/assistant/email_reply_api.py`); the person can delete it before Send. For a Gmail-only account the draft, with the line, is copied for the person to paste into Gmail |
| Proactive "Reply drafted" cards | Same as above, after the person edits it | No, as above | Visible line on model-written drafts only, never on template drafts (`service/proactive/prepare.py`); the person can delete it |
| Mail whose body or forward note is the person's own words: dictated in any of the person's messages in the Ask conversation (four words or longer found word for word, or a shorter body that is the whole of what follows "saying", a colon or a quotation mark; text the app fills in from "Ask about this" does not count), or sent by the typed task engine | Same as above | No, as above | Not marked, on purpose: the text is the person's |
| Report mails from workflows ("Harbor report") sent, drafted or scheduled by email | Same as above | No, as above | Visible line under the report, to whoever it goes to, added before the approval preview (`service/workflows/executor.py`); not under a report that is the person's own words from their request; never on a report sent by Messages |
| The daily plan mail Harbor sends to the person themselves (`service/assistant/day_plan_email.py`) | Same as above | No, as above | Not marked |
| Gmail the model writes through the Google tools helper (its Gmail send, draft, reply and forward tools) | workspace-mcp builds the message (third-party code) | Not without changing or replacing the helper. It needs a separate Google consent. | Visible line added to the body the model passes to the helper, before the approval card, which now shows that text (`service/mail_mark.py`, `service/tools/action_tools.py`); in a formatted (HTML) body it is its own paragraph. Tools of a server the person added are never changed |
| iMessage and SMS (`send_message`) | Messages app | No. Neither carries metadata. | Not marked |
| Slack (`send_chat`) | `chat.postMessage` with the user's token | Yes: the API accepts a message `metadata` object. | Not marked |
| Discord (`send_chat`) | Discord REST API as the user's bot | No metadata field for this on a message. | Not marked |
| WhatsApp (`send_chat`) | The WhatsApp app, through its link and UI automation | No. | Not in release builds ([platforms.md](platforms.md#build-switch)); not marked in a build that has it |
| Notes and files Harbor writes | Notes scripting, file writes | Yes for files (front matter or file metadata); limited for Notes. | Not marked |
| Ideate drafts and meeting notes the person exports or copies | Shown in the app; the person copies or saves them | Yes where Harbor writes the file. | Not marked |
| Study material | Stays in the app | Not needed: it is not published | Labelled "AI-made" in the app |
| Text me texts | Fixed sentences filled with a title (`service/text_me.py`) | Not AI-generated | Out of scope |
| The Slack and Discord bot's replies | Fixed sentences filled with times, days and a first name | Not AI-generated | Out of scope |

Most of these are drafts the person reads, can edit and approves on a card before sending, which
may fall under the assistive-editing exception. That is not settled.

**Decided (EU-01, owner, 5 December 2026):** option (c). Mail Harbor's model wrote gets a visible
line, "Drafted with Harbor, an AI assistant.", after one blank line under the body.

**Decided (owner, 10 December 2026, for 0.2.2):** the line is **off by default**. The Settings
switch stays and provides the marking on request: the person turns it on in Settings › Advanced ›
Replies › Mark mail drafted by Harbor (`mark_mail_drafts` in `~/.moe/mail/settings.json`;
`GET`/`PUT /assistant/mail/drafted-line`). Only a stored `true`, which only that switch writes,
turns it on, so a person who never touched the switch gets off and one who turned it on keeps it.
With it on, the line works as described here; with it off, mail goes without it and a copy the
model echoes is taken out. **Open (counsel):** whether an opt-in visible line meets 50(2) for the
paths marked "No" above; with the default off, those paths carry no marking unless the person
turns it on.
It also goes under a note the model writes above a forwarded mail, never under the forwarded
original. It is never added to words the person dictated in any of their messages
in the conversation (four words or longer found word for word, or a shorter body that is the whole of what follows "saying", a colon or a quotation mark; text the app fills in from "Ask about this" does not count), to templates, to texts or chat messages, or twice. A reply that quotes an earlier Harbor mail can show the quoted line as well as its own. The line is visible,
not machine-readable, because Mail's scripting cannot add headers. The Ask approval card cannot be edited, so for Ask sends the line can only be removed by
turning the setting off; in the Brief composer, on "Reply drafted" cards and in a Mail draft
window the person can delete it. Harbor strips the line before it learns the person's writing
style from their sent mail.

Since 6 December 2026 the line also goes under Gmail the model writes through the Google tools
helper and under workflow reports sent by email, which answers option (b) for the helper's mail
tools: they are marked, not blocked.

Still unmarked, as the table records: the forwarded original under a forward note, Harbor's
daily plan mail to the person, iMessage and SMS, Slack, Discord, and files, notes and exports Harbor writes. Option (a), machine-readable marking where feasible (Slack `metadata`, file front matter,
Ideate and meeting-note exports), is not done and stays **Open**.

**50(4).** A person who publishes AI-written text on matters of public interest has their own
disclosure duty unless a person took editorial responsibility for it. That duty is the user's.

## Other laws: one-line determinations

"Applies if" names the change that would bring it in. These are the project's readings as of the
date above; each rests on the audit notes in the findings file, not on a lawyer's opinion.

**European Union**

- **Cyber Resilience Act:** does not apply while Harbor is free and not monetised. Applies if it is
  sold, has in-app purchases, ads, paid support or is otherwise commercial: then vulnerability
  reporting to ENISA applies (from 11 September 2026) and CE marking by 11 December 2027.
  [SECURITY.md](../SECURITY.md) is the vulnerability-handling basis either way.
- **Product Liability Directive (EU) 2024/2853:** applies to products placed on the market after
  9 December 2026; free and open-source software supplied outside a commercial activity is
  excluded. Does not apply as Harbor is distributed today; applies if commercial. **Open:** whether
  free App Store distribution changes that.
- **European Accessibility Act:** does not apply. Harbor is not one of the products or services the
  Act lists.
- **Digital Services Act:** does not apply to Harbor, which is software the person runs, not an
  intermediary service. The App Store asks every developer for a trader declaration; that is
  Apple's process (see [store/OWNER_CHECKLIST.md](store/OWNER_CHECKLIST.md)).
- **Data Act:** does not apply. Harbor is software, not a connected product or related service
  that generates data for a data holder. Applies if a Harbor device or hosted service is ever made.
- **GDPR:** the publisher is not a controller of what Harbor reads, which stays on the person's
  device (see [PRIVACY.md](../PRIVACY.md)). Applies to the publisher for the Google test-user list
  and anything people post on GitHub.

**United Kingdom**

- **Online Safety Act:** does not apply. The publisher runs no user-to-user or search service; web
  lookups call third-party services from the person's own device. Applies if a hosted Harbor
  service or hosted bot is ever run.

**United States**

- **California AB 2013 (training data):** applies to Harbor's own fine-tuned models. See
  [training/AB2013.md](training/AB2013.md).
- **California Digital Age Assurance Act (AB 1043), from 1 January 2027:** may apply to both the Mac
  and the iPhone app, including the GitHub download. **Open:** owner and counsel to confirm the
  duties for a free app with no accounts, and the final text of any amendment.
- **Texas SB 2420, Utah and Louisiana app-store age laws:** apply to the iPhone app if it is offered
  on the App Store; Apple's age-range signal is the expected route. **Open:** owner and counsel.
- **California SB 243 (companion chatbots):** does not apply to a productivity assistant used only
  for those purposes. Applies if companion-style features are added. Open-ended chat sits near the
  edge; a fixed crisis-referral reply would be a cheap hedge (finding EU-10, owner decision).
- **California AI Transparency Act:** does not apply. Harbor generates no images, video or audio.
  Applies if it ever does.
- **Colorado AI Act:** does not apply. Harbor makes no consequential decisions about people.
- **Utah AI disclosure law and Texas TRAIGA:** do not apply to Harbor as built. Harbor is not a
  supplier in a consumer transaction and is obviously an AI assistant.

**Elsewhere**

- **South Korea, AI Basic Act:** applies if Harbor is offered on the Korean App Store (advance notice
  of AI use and labelling of generated output). The mail line above labels mail only. **Open:**
  whether that, with the in-app notices, is enough. Recommended: leave Korea out of store
  availability until counsel confirms.
- **Brazil, ECA Digital:** applies if Harbor is likely to be used by minors. Harbor is now for
  people 18 and over, with adult store copy and a 16+ App Store rating (see
  [store/age-rating.md](store/age-rating.md)). **Open:** whether that is enough for Brazil, or
  whether to leave Brazil out.
- **China mainland:** applies to any generative AI app offered there (an ICP filing and a
  generative-AI filing, which an individual foreign developer cannot get). Leave China mainland out
  of store availability.
- **Japan, Canada, India, Australia:** no current AI-specific duty reaches Harbor as built. Australia's
  adult-confirmation download gate applies only to apps rated 18+.
