# Security on Linux: text for the changelog and privacy page

Draft. Only what is merged belongs in the final text; lines marked (not merged) wait for their PR, and
lines marked (not offered yet) are merged but can't be reached in an installed Harbor.

## Changelog

- Commands, skills and the readers that open documents run in a sandbox: bubblewrap where the system
  allows it, otherwise Landlock with a seccomp filter. Inside it they can't see Harbor's own data, your
  passwords or your keyring, and write only where you allowed. If neither sandbox can start, they are
  refused with the reason; they never run unguarded. `harbor doctor` says which sandbox is in use.
- On Ubuntu 24.04 and later the Landlock sandbox is used: Ubuntu keeps bubblewrap from starting
  without an AppArmor profile, and Harbor doesn't install one yet.
- Passwords, keys and sign-in tokens are kept in your system keyring (GNOME Keyring, KWallet or
  KeePassXC). Where there is no keyring, Harbor keeps them in its own encrypted password file, opened
  with a passphrase you type. They are never in a plain file.
- Before a command can reach your passwords, your keyring, Harbor's own files or a program that
  starts at login, Harbor asks, also when the command names them through a wildcard.
- Harbor's folder can be encrypted with gocryptfs, off by default, with a recovery key that opens it
  without Harbor. (not offered yet: it needs the launcher's vault step)
- Older copies of your passwords left in the keyring after Harbor moved to its encrypted file can be
  removed, with your yes, from Harbor's window; only copies the file holds go. (not offered yet: no
  screen asks for it)
- Reset Harbor also deletes what Harbor saved in your keyring and its encrypted password file. Other
  apps' entries stay.
- Not here yet: changing the password file's passphrase, and Harbor making new tools on Linux.

## Privacy

- **Stored on this computer:** passwords, keys and sign-in tokens in your system keyring, or in
  Harbor's encrypted password file (AES-256-GCM, its key made from your passphrase with scrypt). The
  passphrase itself is never stored.
- **Who can read them:** on Linux, any program you run can read any item in your keyring while it is
  unlocked; that is how Linux keyrings work. Harbor's own commands are kept away from it by the
  sandbox. The encrypted file can be read only with your passphrase.
- **The encrypted folder,** when you turn it on, hides what's in Harbor's files on the disk, not how
  many there are or their sizes. While it is open, programs you run can read the files. The plain
  copy is deleted without being overwritten, so a backup, snapshot or SSD may still hold it. (not
  offered yet)
- **Leaves this computer:** nothing. The sandbox, the keyring, the password file and the encrypted
  folder all work offline.
- **Reset Harbor** deletes what Harbor saved in the keyring and the password file.
