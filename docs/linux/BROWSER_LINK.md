# The browser link on Linux: threat notes and design

Status: the design is approved to build, with the conditions now written into it. It merges only
switched off, with no port open before pairing, and after an independent audit of the exact commit.
Turning it on in a published build is the owner's decision.

"Switched off" is a build setting, `browser_link` in `build_features.json`, read by
`service/build_features.py`. It is off unless whoever builds Harbor turns it on, and no build does
so today; a packaged Harbor ignores the environment, and a source checkout needs
`HARBOR_BROWSER_LINK=1`. While it is off there is no pairing code, no port even for a browser paired
earlier, no browser turn, and both tools are hidden with a reason. Settings shows nothing either, unless
a browser was paired in a version that had the link. Then it is listed there, only to be removed.

It covers the extension for Chromium-family browsers and Firefox, and the loopback listener it
talks to. Browser history is separate: Harbor reads it from a private copy of the browser's own
file, with no extension and no listener.

On a Mac this link has never been turned on in a shipped build (`BrowserBridgeConfiguration`
has no peers, and `browser-extension/shared/action-executor.js` runs only on made-up pages). So
everything below is new attack surface, not a port.

## What it is for

1. Read a page the person has open, when they ask about it.
2. Act in the browser (open, follow a link, click, type), each on a confirmation card.
3. Read the person's open Canvas pages into Study.

## What must hold

- Off until the person pairs a browser. Before that, no port is open.
- Nobody but the paired extension can give Harbor a page, and nobody but Harbor can ask for one.
- Another user of the computer learns nothing and changes nothing.
- A page cannot make Harbor act. It can at most put text in front of the model, like any web page.
- Harbor reads only sites the person allowed in the extension, never a private window.
- Nothing is clicked or typed without a card that shows exactly what, and where.

## Who might attack

| Who | Can do | What stops them |
|---|---|---|
| A web page | Open a WebSocket or send a request to 127.0.0.1 | Origin must be an extension's; browsers do not let a page forge it. No CORS header is ever sent. Then the pairing key |
| Another extension in the same browser | Sends its own, real extension Origin | It has no key. At pairing it would need the code |
| Another user on this computer | Connect to the port, send any Origin, or take the port first while Harbor is closed | The key. They cannot read this user's files, the keyring or the card. See "Port taken by someone else" |
| A program of the same user | The same, and read this user's files and keyring | Not stopped, as everywhere else on Linux: it could read the browser profile itself. Stated, not hidden |
| A sandboxed skill or shell command | May reach loopback when its grant allows network | It sees neither the keyring nor the runtime folder, so it has no key |
| Text on a page that Harbor reads | Tries to instruct the model | See "A hostile page" |
| A compromised copy of our extension | Lie about pages and private windows, and drop or fake results | Only what the link allows: it can feed text and refuse actions. It cannot approve a card, reach another Harbor route, or read anything from Harbor except the commands sent to it |

## Pairing

1. The person presses "Connect a browser". Harbor makes a code of 12 base32 characters (60 random
   bits), opens the listener and shows the code. The code lives 120 seconds, works once, and
   dies after 3 wrong tries. It is held in memory only and is never logged. Only the card's own
   route returns it; no tool does, so a model cannot read it.
2. The extension and Harbor each send a fresh P-256 public key. Both derive
   `HKDF-SHA256(secret = ECDH || code, salt = SHA-256(both public keys, both nonces, Origin),
   info = "harbor-browser-link/1 " + purpose)`. The code is part of the secret input, where HKDF
   expects secrets, not of `info`, which it treats as public.
3. The extension proves it knows the code with an HMAC over the protocol version, the label
   "extension" and the whole exchange. Harbor checks it. Only a correct proof gets an answer:
   Harbor's own HMAC, with the label "harbor", which the extension checks before it stores any key.
   After a wrong proof Harbor sends no HMAC at all, only a refusal.

The code itself never crosses the port. Someone in the middle has to find 60 bits within 120
seconds, about 10^16 tries a second; a recording made then is of no use later, because the key
also needs one side's private value. A wrong proof uses up one of the 3 tries, counted for the
code and not for the connection, so another local user can spoil a pairing but cannot win one.

Harbor keeps the 256-bit link key through `service/linux/secrets.py` (`com.harbor.browser-link`):
the keyring, or the passphrase-locked file where there is no keyring. The extension keeps
it as a non-extractable WebCrypto key in its own storage. The record of who is paired (name,
Origin, dates; no key) is a 0600 file. When neither store is usable, pairing is refused with the reason.

## Each connection

- WebSocket on 127.0.0.1 only, in its own server with two things on it: the socket, and 404. It
  shares no routes with the service API, and the API's refusal of any `Origin` is not loosened.
- Checked before the upgrade: exactly one `Host` equal to `127.0.0.1:<port>`, exactly one `Origin`,
  and that Origin is one recorded at pairing (or, while a code is showing, any
  `chrome-extension://` or `moz-extension://` one).
- Harbor proves itself first. The extension sends its pairing id and a nonce; Harbor answers with
  its nonce and an HMAC over both. The extension sends nothing about any page until that passes.
  Then the extension proves itself the same way. The two proofs use different labels, so one
  cannot be played back as the other.
- Both nonces go into fresh keys, one for each direction. Every message after that is AES-256-GCM
  with a counter as the nonce, and the counter must go up by exactly one. The protocol version and
  the sender's role ("harbor" or "extension") are bound into both proofs and into the associated
  data of every message. A message that is repeated, dropped, reordered or changed closes the connection.
- Limits: 4 connections that have not proved themselves, 5 seconds and 4 KB for them to do it; one
  live connection per pairing; 256 KB a message; a bounded number of requests in flight.

### Why encryption and not only HMAC

The design asked for HMAC frames. `service/browser/bridge_protocol.py` says why that is not enough
here: its frames give integrity, not secrecy, and it demands a private channel. A loopback port is
not private on a computer with several users. With AES-GCM the channel itself is protected, which
is what that rule asks for, and it authenticates every message as HMAC did. The proofs at
connection time stay HMAC. `bridge_protocol.py`, the Mac bridge and the three contract mirrors
are not changed.

### Port taken by someone else

Harbor tries four fixed ports, 8768, 8769, 8771 and 8772, and the extension tries the same list.
(8765 is the service, 8766 and 8767 the Air node, 8770, 8775 and 8779 are used by the test tools. A
test fails if the list meets a port Harbor uses elsewhere.)
If another user's program sits on one, it cannot give the first proof, so the extension moves on
and has told it only a pairing id and a nonce. If it passes messages on to the real Harbor, it
carries sealed ones it cannot read or alter. The worst it can do is stop the link working.

### No forward secrecy

The keys of a connection come from the stored link key and the two nonces, with no fresh key
exchange. Someone who recorded the traffic and later gets the link key can read that recording.
On loopback only root can record it, and root can already read the browser, so this is accepted.

## Who may use it

Reading and acting are allowed only in a turn the person started in Harbor's own window. A
question typed with `harbor` in a terminal is answered as usual but can't use the browser: that
command connects to the service itself, so nothing shows that the person typed it. The service refuses them, with a test for each, in a workflow, a scheduled job, a
proactive cycle, a skill, a request through the phone gateway, and a message that arrived as a
text or through Slack, Discord or WhatsApp. The source of the turn is set by the service when the
turn starts: the request must carry the app key over a connection that Harbor's own card opened
(`service/linux/peers.py`) and name no other caller in a forwarding header
(`tests/test_linux_browser_card.py`). A build without that check, like one without the build setting, keeps the whole link off. The default is
refusal: a source that is not recognised cannot use the browser.

When the model in use is a cloud one, page text would go to that provider. The existing cloud
rules apply before anything is read, and the answer to the person names the provider. PRIVACY.md
needs: "If you use a cloud model, the text of a browser page you ask about is sent to that
provider, after Harbor removes what looks like a password, key or card number." It has that
sentence now, under "Cloud AI models".

## Reading a page

- The manifest asks for `activeTab`, `scripting`, `storage` and 127.0.0.1. Sites are optional
  permissions: none is granted at install, and the person grants each from the extension's own
  popup. The extension checks the grant again at every read. The service keeps no list of its own
  that could disagree.
- `"incognito": "not_allowed"` in both manifests, so it is not loaded in private windows. The
  extension also refuses any tab marked private, and the service refuses a page that says so.
- Pressing "Share this page" in the popup sends that one tab, once, with no lasting grant.
- The tool reads only on request in a conversation. Nothing is read in the background, nothing
  is stored, and browser pages do not feed memory, Brief or Day.
- Form values, password boxes, hidden text, frames and drafts are never collected, and
  secret-looking strings are removed, by the existing `live-acquisition.js` and
  `private-filter.js`. This is a filter, not a proof.
- The address is checked again after the page has loaded, because a name can lead to a private
  network and a page can redirect. If the final address is this computer or a private network,
  nothing is read.
- The list of open tabs holds only tabs on allowed sites. It does not give the titles, addresses
  or number of the others.
- Only http and https pages. Never the browser's own pages, an extension's page, or a local file.

## Acting

| Action | Confirmation |
|---|---|
| List allowed tabs, read, scroll | None, as for reading a web page |
| Open an address, follow a link | Card with the full address, every time |
| Click that sends or submits | Card that also shows where the form goes and what would be submitted. If that cannot be worked out, it is refused |
| Any other click | Card with the button's words and the site, every time |
| Type or choose | Card with the field's name, the exact text and the site, every time |

This is stricter than the Mac's contract, which would let a link inside the same site go without
a card. It can be relaxed later; it is not the place to start.

- The category is one that is always confirmed. Full access and "Always allow" do not lift it,
  and View-only mode refuses it.
- The card names one element in one load of one page. Before acting, the extension checks that
  the page has not navigated, that it is the same element, and that its words, kind and site are
  still what the card said. If not, nothing is done. That closes the gap between reading and acting.
- With more than one browser connected, the card names the one it is about.
- The card for typing says that the text replaces what is in the field.
- What Harbor says afterwards is its own sentence ("pressed the button") and holds nothing the page
  wrote: no label, field name, choice or address. The outcome is a type of its own
  (`registry._BrowserResult`) that is never searched for words, so a page cannot name a button so
  that Harbor reports a press as refused, asks a question, or stops later actions.
- Never, even with a card: password, card-number, one-time-code and file fields; fields that ask for
  a recovery or seed phrase, a memorable word or the answer to a security question, in English and
  the larger other languages (`ACCOUNT_SECRET` in `page.js`); a button or link
  `model-view.js` lists as consequential (pay, delete, sign out and the like); an address that
  is not http or https, or that points at this computer or a private network.
- A button that submits a form, or whose words are "send", "post", "publish", "submit", "buy",
  "approve", "authorize", "withdraw", "allow", "log in" or their like, never passes as an ordinary click.
- One action at a time. If the connection drops after an action was sent, the result is "unknown",
  Harbor says so, and it is never sent again.
- No arbitrary JavaScript in either direction. The extension knows a closed list of commands.

## The commands

Harbor sends `{"id", "do", "args"}`, sealed. The extension answers `{"id", "ok": true, "data"}` or
`{"id", "ok": false, "error"}`, with one of: `no_tab`, `not_allowed`, `private`, `changed`, `gone`,
`forbidden`, `unsupported`, `failed`. Every error means nothing was done. An action that was begun
and whose end is not known gets no answer, which Harbor reports as unknown. Any other command, a
missing field or an extra one is `unsupported`.

| do | args | data |
|---|---|---|
| `tabs` | `{}` | `[{tab, title, url, active}]`, allowed sites only, at most 50 |
| `read` | `{tab}` (`null`: the active one) | `{tab, page, url, title, text, next, partial, removed, elements}`; `next`: where `more` goes on, `null` when `text` is all |
| `more` | `{tab, page, from}` | `{text, next}`: at most 128 KB of the same reading, `next` null at its end |
| `describe` | `{tab, page, ref}` | One element as it is now, with `form` when it submits one |
| `open` | `{url}` | `{tab, url}`: a new tab, after loading, with the final address. Nothing of the page |
| `click` | `{tab, page, ref, expect}` | `{url}` after the page settled |
| `type` | `{tab, page, ref, text, expect}` | `{}`; replaces what is in the field |
| `choose` | `{tab, page, ref, option, expect}` | `{}` |
| `scroll` | `{tab, page, to}`, `"up"`, `"down"` or a ref | `{}` |
| `school` | `{}` | `[{tab, title, url}]` of allowed tabs that look like a school site |
| `forget` | `{}` | `{}`; the extension drops its key and the connection |

- `site` is the page's origin, such as `https://example.com`. Harbor's card shows the origin it
  checked itself when the page was read, and refuses an element that names another.
- `page` is a random name for one load of one page. After a navigation every use of it is `changed`.
- `elements` are `{ref, kind, label, site, url?, options?, submits}`. `kind` is `link`, `button`,
  `field` or `choice`; a link has its full address, a choice its options. `submits` is true for
  whatever would send a form, and for a button whose words say so.
- `form` is `{url, method, fields: [{label, value}]}`: where it goes and everything that would go.
  When a field cannot be shown (a password, a file, a value set by a script), `form` is null, and
  Harbor refuses the click.
- `expect` is what the card showed: the element exactly as `describe` gave it, `form` included. The
  extension builds it again at the moment of acting, and any difference is `changed`.
- `text` is filtered, like everything else that leaves the page.

## A hostile page

Page text is fenced as untrusted for the model and counts as an untrusted read for the turn, so the
existing rules on what may run after one apply. The text can still persuade the model to *propose*
something. Everything that leaves the computer, and every browser action, then stops at a card
showing the real address and words. The address is shown in full and in ASCII (punycode for
other scripts), because an address can carry data out in its query.

## Canvas pages for Study

The person presses the button in Study. Harbor asks the extension for open tabs on school sites the
person has allowed, over the same sealed channel in pieces of at most 128 KB. There is no second
HTTP route: the design's signed `POST /bridge/study/import` would be one more thing listening. The
service checks the school host again with `is_school_url`, applies Study's limits (12 pages,
150,000 characters each) and calls the import function in process.

Harbor's route for the button, `POST /browser/link/study`, has the same rule as a chat turn: the app
key, over a connection Harbor's card opened. Anything else is refused before a page is asked for.

## Turning it off

"Disconnect" deletes the key and the record, closes the connection at once, and closes the port
when no browser is left. The extension forgets its key when told, or when a person removes it.
A pairing unused for 90 days lapses, as a paired phone's does.

This also works in a build without the link, so a key from an earlier version is never stuck. Harbor
doesn't delete it by itself there: a damaged build file also reads as "off". If the key can't be deleted
at that moment, such as from a locked keyring, the pairing still stops working at once. Harbor says that
it failed and tries again the next time it starts with the link on; without the link, the browser stays
listed so that the person can try again.

## What is accepted, and said in the interface

- A program running as this person can read what the browser shows, with or without Harbor.
- Another local user can see that something listens on the port, and can stop the link working.
- The filter for secrets on a page is a best effort.
- The browser resolves names itself. A site whose name points somewhere public when checked and
  at a private network when the page loads is caught only by the check after loading: by then the
  browser has made the request, though nothing of the answer is read.
- A recording of the link can be read by someone who later gets the link key.
- "Not a private window" is the browser's word, through the extension. There is no second witness
  as the Mac plan had.

## What it can't do

- A form with a hidden security token can't be sent: the card can't show everything that would go,
  so Harbor refuses. Many forms behind a login have one.
- "Submit", "Pay", "Confirm" and the like are never pressed, and neither is a "Send", "Allow" or "Log in" button
  with no form behind it. The list of words is English. A button in another language that sends through the
  page's own script gets the card of an ordinary click, with its words and the site.
- The words for secret fields cover English, Spanish, Portuguese, French, Italian, German, Dutch,
  Polish, Turkish, Russian, Chinese, Japanese, Korean, Arabic and Hindi. In another language only the
  field's type, such as a password box, protects it. A harmless box may be refused: the person fills it in.
- A page is read up to about 32,000 characters, without frames. Harbor says when a part is missing.
- Rich-text editors, file choosers and lists that take several answers can't be filled in.
- Disconnecting in the browser doesn't tell Harbor, so the panel says to remove it there too.

## Proof before it ships

- Unit tests for every refusal above, driven by a raw client that sends what a browser would not.
- The real extension, in headless Chromium and Firefox in CI: pair, read, type, send a form, reload,
  disconnect (tests/linux/connect/test_browser_live.py). It shows that both reach `ws://127.0.0.1`
  with no prompt, that Chromium's background script comes back by itself after it is stopped, and
  that Firefox names tabs under an optional permission alone.
- Not shown by it: the same for Chromium, whose test copy is given the site at install; the
  browsers' own permission question; "Share this page"; any browser with a window; and Chrome,
  Edge, Brave and the others, which may treat this computer's addresses differently.
- A review of the exact commit by someone who did not write it.
- Not possible here: the Chrome Web Store and Firefox signing, which need the owner's accounts.
