# The encrypted vault on Linux

Off by default. When it is on, everything under `~/.moe` except the engine's models is
encrypted on disk whenever Harbor is closed. `docs/vault.md` describes the Mac's vault; this
page says what is different here. The code is `service/linux/vault.py`.

## How it works

- `~/.moe` becomes the mount point of a [gocryptfs](https://nuetzlich.net/gocryptfs/)
  folder: AES-256-GCM for content, AES-256-EME for names, through FUSE, without root. It
  needs the `gocryptfs` (2.x) and `fuse3` packages. `availability()` says in one sentence
  what is missing.
- The encrypted files are in `~/.local/share/harbor/vault/cipher`, and the record is
  `vault.json` beside it, 0600 in a 0700 folder. `XDG_DATA_HOME` is not followed here: a
  launch without the same value would not find the record, and would take a locked vault for
  "off".
- The models stay outside, in `~/.local/share/harbor/engine/models`.
- With `HARBOR_HOME` set there is no vault.
- Open means that the kernel's mount table shows a gocryptfs mount of our own encrypted
  folder on exactly `~/.moe`, gocryptfs answers, and the vault's marker is in it. A marker
  in a plain folder doesn't count, nor does a mount whose gocryptfs has died.

## Starting and quitting

The launcher runs `python -m service.linux.vault mount` before anything reads or writes
`~/.moe`, its own log folder included, and `unmount` after the service and the engine have
stopped. It takes its one-Harbor-at-a-time lock first, and only the holder of that lock unmounts.

Turning the vault on or off can take minutes. The command should not be tied to the launcher's
life, but if it is stopped at any moment, by a kill or a power-off, the next launch goes back or
finishes. With `--progress` it prints a line every half second to read. If the launcher goes
away it carries on, and the vault stays open until the next Harbor quits.

`"needs": "passphrase"` in its answer means: ask for the passphrase of Harbor's password file,
then run it again with `--passphrase`.

### A request waits for the person's yes

Only Harbor's own window may ask for the vault to be turned on or off (`POST /linux/vault`).
That writes `enable-requested` or `disable-requested`. A file anything running as the person can
write, so it is never enough by itself: `mount` carries it out only when it is also given the
person's yes for it. There is no `turn-on` or `turn-off` command. What a launcher must do:

1. Run `mount`. Its answer has `"pending": "on"` or `"off"` while a request waits; the vault
   stays as it was, and the service may start.
2. Show it in Harbor's window, before the service starts or before it reads `~/.moe`: "Turn on
   the vault? This moves your data and can take minutes" (or "Turn off …"), with Yes and Not now.
   Nothing else may answer for the person: not a command, a setting, a timer or the service.
3. On Yes, run `mount --agreed-on` (or `--agreed-off`). It carries out only the request that is
   waiting and matches; a yes for the other one does nothing.
4. On Not now, run `decline`: the request goes, and nothing else changes.

Until a launcher does this, a request is shown in Settings as waiting and is never acted on.

A second launch waits five seconds for the first and then stops with the code "busy". A launcher
that does all this sets `HARBOR_VAULT_STEP=1` for the service; without it `GET /linux/vault` says
the vault isn't available and refuses to turn it on.

`status` and every answer name the models' folder in `models`. `state` is "active" while the vault
is on, locked or not, and only "off" means that `~/.moe` is an ordinary folder.

While the vault is on, the models are where `service.vault.outside_engine_dir()` says, in
`models`; when that is None they are in `~/.moe/engine/models`.

## The key and the recovery key

Harbor makes 256 random bits and keeps them with the saved passwords
(`service/linux/secrets.py`). The same 64 hex digits are the gocryptfs master key and the
password in front of it, and the recovery key is those digits in groups of four. So the
recovery key opens the files when the saved key is lost, when `gocryptfs.conf` is lost, and
without Harbor:

    gocryptfs -masterkey=stdin -- CIPHER_FOLDER EMPTY_FOLDER

`gocryptfs -init -masterkey=...` is not used. Before 2.5 (Ubuntu 24.04 has 2.4.0) it accepts
the option and makes a random key instead, so the recovery key would recover nothing. Harbor
runs `-init` with a throwaway password, then `-passwd -masterkey=stdin` with the real key,
and proves it: the copy is compared through a mount made from the key alone, before the plain
files are erased.

The key reaches gocryptfs on standard input only. It is never in an argument, the
environment, a file or a log, and gocryptfs's own messages are thrown away, because they can
hold file names.

## On, off and crashes

Settings writes a request, and the next launch acts on it before the service starts, once the
person said yes to it in Harbor's window (above). Each step is recorded, and on the disk, before
it is taken.

**On:** `start`, `key` (saved and read back), `cipher`, `moving`, `staged` (the plain folder is
now `~/.moe-vault-migrating`), `mounted`, copy, compare every file by SHA-256, `copied`, then
`active`. Only then are the models taken out of the plain copy and the copy erased; that is
tried at every launch until it works. Anything that fails or is cut short before `active` goes
back: the plain folder returns in one rename, then the encrypted folder is renamed
`cipher-being-deleted` and deleted, and then (`undoing`) the key goes. The deletion comes before
anything is saved, so a disk the turn-on filled is freed first; a deletion cut short is finished
at the next launch and never taken for a whole vault. If the disk is still too full to go back,
the message names the folder that holds the space.

**Off:** `copying-out` to `~/.moe-vault-returning`, compare every file by SHA-256, close the
vault, `detached`, rename the copy to `~/.moe`, put the models back, `off`, then delete the
encrypted files and the key. Cut short before `detached`, the vault is on again and the copy
goes. After it, the next launch finishes.

A folder is erased only if it is the one the record names, by inode number. Harbor never
mounts over a folder with files in it, never follows a link in place of one of these folders,
and never forces an unmount, except of a mount whose gocryptfs has died.

Not kept when files move in or out: extended attributes, access lists, hard links between
files (each becomes its own file) and holes in sparse files. Pipes, sockets and devices are refused, except sockets a killed engine left behind.

At every launch a self-test tries in the open vault what Harbor's stores rely on (SQLite in
WAL mode, replacing a file, permissions, links, locks, shortening an open file). If it fails,
the vault is closed and Harbor doesn't start.

## What it doesn't hide or protect

- **The number of files, their sizes to the byte, their times and permissions, and the shape
  of the folders.** Only names and content are encrypted. Names over 175 bytes or so are
  stored in separate files, which shows that they are long.
- **Anything while the vault is open.** Every program you run can then read `~/.moe`.
- **More than your login does.** The key is as strong as the login password that opens the
  keyring, or the passphrase of Harbor's own password file. Someone with a copy of the disk
  has both the files and the keyring and can guess offline. Linux keyrings have no rule per
  program: while the keyring is open, any program you run can read the key.
- **What was there before.** Erasing the plain copy doesn't overwrite it. Snapshots (Btrfs,
  ZFS, Timeshift), backups, the spare blocks of an SSD and swap can still hold plain files.
  Turning the vault off leaves the encrypted ones in the same places.
- **The key in memory, on swap.** The `vault` command holds the key while it works. It turns off
  core files for itself and marks itself not dumpable, so no crash file holds the key and other
  programs of yours can't read its memory or attach to it. Its memory can still be written to
  swap, and to the hibernation image, in plain, unless swap is encrypted. The service holds the
  key too while Settings shows the recovery key.
- **Being changed on purpose.** Content is authenticated block by block, but someone who can
  write to the disk can put back an older copy of a file or delete files unnoticed.

Encrypting the disk or the home folder covers more than this does. The vault is for computers
where that isn't an option, or as well.

## Checks

`tests/test_linux_vault.py` and `tests/test_linux_vault_crashes.py` run everywhere with a
stand-in for gocryptfs, and stop before and after every action. `linux/jail/vault_live_check.py`
runs the real one on Ubuntu in CI. Neither cuts the power.
