# Harbor terms of use

Last updated: 5 December 2026

These are the Harbor project's terms of use. They are not legal advice. Nothing in them takes
away rights you have under the law where you live.

## The licence

Harbor is open-source software by Adi Jain. The code is licensed under the
[Apache License 2.0](LICENSE). That licence governs your use, copying and changing of the code.
As it says, Harbor is provided "as is", without warranties or conditions of any kind, and its
author and contributors are not liable for damages arising from its use, to the extent the law
allows.

Parts of Harbor come from other projects under their own licences. They are listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Who can use Harbor

Harbor is for people 18 and over. It is not directed at children. The cloud AI providers you
can connect set their own minimum ages too (the Gemini API, for example, requires users to be 18
or older); you must meet the age of any provider you connect.

## Harbor uses AI and can be wrong

Harbor's answers, summaries, drafts and suggestions are written by an AI model. They can be
wrong, incomplete or out of date, and they can misread what someone wrote. Check anything
important before you rely on it. Mail Harbor's model writes for you in Ask (including a note on a
forward and Gmail written through the Google tools helper), in the Brief's reply box, on "Reply
drafted" cards and in a workflow's report sent by email carries the line "Drafted with
Harbor, an AI assistant." under it unless you turn that off (Settings › Advanced › Replies › Mark
mail drafted by Harbor); in the Brief's reply box, on a card or in a Mail draft you can also
delete it before you send. Which mail gets it is listed in
[PRIVACY.md](PRIVACY.md#mail-harbor-drafts).

## You are responsible for what you approve

Harbor asks before risky actions unless a setting you control lets it act. It always asks before
it sends mail or messages or changes your calendar in Ask. **Full access is on by default**, and
setup says so: it lets Harbor run commands and change, move and delete single files without
asking. Turn it off in Settings › Privacy › What Harbor may do. "Let Harbor act for me" lets it
add events and reminders by itself; and the "People can ask Harbor" bot can book
meetings for people you let book without asking. When you approve, you are the one sending,
changing or deleting it. Read the card first. You are also responsible for anything you let
Harbor do without asking. [PRIVACY.md](PRIVACY.md#security) lists what asks and what does not.

## Services you connect

Harbor can connect to services run by other companies. When you use one, you agree with that
company, under its terms, and you are responsible for following them. That includes:

- **Google** (Gmail, Calendar, Drive and the other Google services, and the Gemini API);
- **cloud AI providers** such as OpenRouter, OpenAI and the Gemini API, including their minimum
  ages (the Gemini API, for example, requires users to be 18 or older) and their rules on
  acceptable use;
- **Slack and Discord**, including their rules on bots and automation:
  - connecting Slack may need your Slack workspace admin's permission (many workspaces require
    it), and in a work workspace your employer's rules apply ([Slack API Terms of Service](https://slack.com/terms-of-service/api));
  - on Discord the bot is your own application, so you are its developer under Discord's
    [Developer Terms of Service](https://discord.com/developers/docs/policies-and-agreements/developer-terms-of-service)
    and [Developer Policy](https://discord.com/developers/docs/policies-and-agreements/developer-policy),
    and you are responsible for telling your server's members what the bot reads;
- **WhatsApp is not part of Harbor's releases.** The project read WhatsApp's
  [Terms of Service](https://www.whatsapp.com/legal/terms-of-service) and could not show that
  Harbor's WhatsApp connection keeps within them: under "Acceptable Use Of Our Services" they bar
  "auto-messaging", which Harbor's send (it presses Return in the WhatsApp app for you) most likely
  is. They also bar collecting information about users, and reaching WhatsApp through automated
  means, in ways WhatsApp has not authorised; Harbor's reading of the WhatsApp app's store on your
  Mac is not expressly barred, but it is not authorised either. That is the project's reading, not
  legal advice. Someone who builds Harbor themselves can turn WhatsApp on (see
  [docs/platforms.md](docs/platforms.md#build-switch)); they do so against that reading and at the
  risk of their own WhatsApp account;
- **Hugging Face** and the licence of each model you download;
- **your school's rules and Instructure's rules for Canvas**, when you use Study, including rules on
  AI tools and on sharing course material and classmates' posts;
- the web services Harbor looks things up with.

## Other people

Follow the law on recording and messaging other people. Some places require everyone's consent
before a conversation is recorded, so tell people before you take meeting notes. Do not use
Harbor to send messages people have not asked for, or to harass anyone.

## Not for emergencies or professional advice

Harbor is not an emergency service. In an emergency, contact your local emergency number.
Harbor does not give medical, legal, financial or other professional advice; ask a qualified
person.

## Privacy

How Harbor handles data is described in the [privacy policy](PRIVACY.md). **"Learn from my use"
is on by default**, and setup says so: Harbor keeps a private log on your Mac of what you ask and
what it read to answer, for 90 days. Once a Google account has been linked on your Mac, it keeps
only a count line per exchange (time, ids, model, engine and tool names) and does not start keeping
content again, within the limits the privacy policy lists (not yet released: 0.1.10 keeps Google results in this log). Turn it off in Settings › Advanced ›
Privacy and data.

## Changes

If these terms change, the date at the top changes, and the change is listed in the release notes
of the next release.

## Contact

Open an issue at <https://github.com/adjad/Harbor/issues/new/choose>. Issues are public, so do not
include personal data.
