# App Review notes

App Store Connect › the version › App Review Information › Notes. The reviewer has an iPhone (and
may test on an iPad, since iPhone apps are reviewed there too) and no Mac running Harbor. Each mode
below says how they can test it. Background and the owner's remaining steps are in
[ios/docs/app-store.md](../../ios/docs/app-store.md).

## Before submitting

- Run iPhone mode on a real 8 GB iPhone first: download, load, a long chat, lock the phone during
  the download, background and return, delete the model. The memory check is arithmetic and has
  never run on a device (finding IOS-07).
- Create a **demo cloud key** for the reviewer: an OpenRouter key with a low spending limit, used
  for nothing else. Revoke it once review is over. Paste it into "Demo account" or the notes, never
  into the repository.
- Decide whether Mac mode ships in the store build ([OWNER_CHECKLIST.md](OWNER_CHECKLIST.md),
  IOS-05). If it ships, record a short video of pairing and a chat, and attach the link.

## Notes to paste

Fill the `<<OWNER: …>>` parts.

> Harbor is a private AI assistant. It has no account, no server of its own and no in-app
> purchases. It runs in one of three modes, chosen in Settings:
>
> **iPhone mode** runs Google's Gemma 4 E2B model on the phone. It needs an iPhone with 8 GB of
> memory (iPhone 15 Pro or later). Settings › iPhone downloads the model weights, about 3.8 GB,
> from Hugging Face; the download is weights only, no code, and is checked against fixed SHA-256
> hashes. After that, chat works offline.
>
> **Cloud mode** sends chats to a cloud AI service with the person's own API key. To test it:
> Settings › Cloud, choose OpenRouter, paste this key: `<<OWNER: demo key>>`. The first message
> asks for permission to send to openrouter.ai. The key has a small spending limit and will be
> revoked after review.
>
> **Mac mode** sends chats to Harbor running on the person's own Mac, over their own Tailscale
> network. It needs Harbor for Mac and Tailscale on both devices, so it cannot be tested without
> that setup. A video of it: `<<OWNER: video link>>`.
> *(If Mac mode is hidden in this build, replace this paragraph with: "Mac mode is not in this
> build.")*
>
> **Network exception.** Mac mode talks to Harbor on the user's own Mac over Tailscale, which the
> user installs and signs in to separately. Traffic travels inside Tailscale's WireGuard tunnel.
> The app accepts a pairing only for a `*.ts.net` MagicDNS name or a Tailscale `100.64.0.0/10`
> address, shows the address and asks before pairing, and sends its token only after the Mac
> proves (HMAC-SHA256) that it holds the same pairing. Tailnet names differ per user, so the
> exception covers `ts.net`; `NSAllowsLocalNetworking` is needed because iOS refuses plain-IP
> connections otherwise, and the 100.x address is the fallback when MagicDNS is off. A custom cloud
> URL may use plain HTTP only to a `*.ts.net` name; every other cloud URL must be HTTPS.
>
> **Increased Memory Limit.** The on-device model needs about 4 GB of memory while it runs. The
> app checks the device's memory before offering the download and does not load the model on
> phones that cannot hold it.
>
> **Bring your own key (3.1.3(f)).** Cloud mode uses the person's own account with a cloud provider
> of their choice. Harbor sells nothing, takes no payment, unlocks no feature, and has no purchase
> links. The app works fully in iPhone mode without any key.
>
> **Safety and reporting.** The empty chat says "Harbor can be wrong. Check anything important."
> Under each answer, ••• offers "Report this reply", which opens the project's public issue form;
> the app sends nothing itself. Settings › About links the privacy policy, terms, support page and
> acknowledgements. Chats stay on the phone and are left out of backups.
>
> Privacy policy: https://github.com/adjad/Harbor/blob/main/PRIVACY.md
> Support: https://github.com/adjad/Harbor/blob/main/SUPPORT.md
> Source code: https://github.com/adjad/Harbor

## Contact

App Review contact name, phone and email: `<<OWNER: contact for App Review>>`. Apple does not
publish these.

## If a Mac App Store build is ever submitted

Not planned ([mac-distribution.md](mac-distribution.md)). If a reduced store edition is made, its
notes must also explain: the model download the person starts after install (weights only, from
Hugging Face) and that no other engine app is required; which actions ask first and which run
without asking under Full access, "Let Harbor act for me" and the meeting bot (as listed in
[PRIVACY.md](../../PRIVACY.md#security)); which features were left out of the store edition
and why (App Sandbox); and the line "Drafted with Harbor, an AI assistant." that Harbor adds under
mail its model wrote when the person turns it on (off by default, Settings › Advanced › Replies). Rate it per
[age-rating.md](age-rating.md) and answer encryption per [export-compliance.md](export-compliance.md).

## Age

Harbor is for people 18 and over; the App Store rating is 16+ ([age-rating.md](age-rating.md)).
If App Review asks, say so: the app asks no age and keeps none, it is not directed at children,
and its cloud providers set their own minimum ages (the Gemini API's is 18).
