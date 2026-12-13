# Mail and contacts on Linux: text for the changelog and privacy page

Draft. Only what is merged belongs in the final text; lines marked (not merged) wait for their PR.

## Changelog

- Connect an ordinary email account (IMAP and SMTP, with an app password) in Settings, under Accounts. Harbor reads,
  searches, summarizes and answers its mail, and opens its attachments. (not merged)
- Connect Gmail the same way. Reading is the default; you choose at sign-in whether Harbor may also send. (not merged)
- Send, reply in the same thread and forward, after the usual confirmation. If a mail server doesn't confirm a send,
  Harbor says so and never sends it again by itself. (not merged)
- Search, attachments, sent mail and sender checks cover every connected account. When one can't be reached, Harbor
  names it. (not merged)
- Every card for an email shows which account it goes out from, and it is sent from that account or not at all. The daily
  plan email leaves from the account shown when you turned it on. (not merged)
- A forward's card shows the email itself: who wrote it, its subject, date and attached files. Harbor forwards that exact
  email or nothing. If two different emails in your mailbox carry the same ID, Harbor says so and sends nothing. When no
  saved contact matches a name, Harbor asks about people you've emailed. (not merged)
- Contacts come from Google, a CardDAV server, a folder of `.vcf` files, or the people you have written to. Harbor also
  keeps its own list. (not merged)
- "Draft an email" opens a filled-in message in your own mail app, where you review and send it. It needs a desktop with the Email portal, and it can't be a reply in a thread.
- The daily plan email can be turned on: it goes only to one of your connected accounts' own addresses, never to an
  alias. An ordinary (IMAP) account counts only when it signs in with its email address as the user name; one that signs
  in with a different user name can't receive it, because its address isn't proven. (not merged)
- Not here yet: archiving or flagging Gmail messages, and Microsoft accounts (built, but hidden until Harbor has a Microsoft client id).

## Privacy

- **Stored on this computer:** the mail and contacts Harbor has read, in its own folder, like the Mac version.
  Passwords and sign-in tokens are kept only in the system keyring or Harbor's encrypted file, never in a plain file.
- **Leaves this computer:** sign-in and mail traffic go straight to the mail, contacts or Google servers you connect,
  over TLS with the certificate checked. No Harbor server is involved.
- **Your password:** if your mail is kept by another company, Harbor names its servers before your password goes there.
- **When:** mail is checked on a schedule while an account is connected. An email is sent only after you confirm it.
- **Disconnecting** an account removes its password or token, its saved mail and what Harbor learned from it.
