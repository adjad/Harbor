# Harbor's encrypted vault

Settings › Advanced › Privacy and data › **Encrypted vault** keeps everything Harbor stores
about the person encrypted on disk whenever Harbor is not running: chats, memory and
learned facts, mail and text caches, Study, Day plans, logs and backups, which is
everything under `~/.moe` except the engine's models.

## How it works

- **Container.** `~/.moe` becomes the mount point of an APFS sparse bundle,
  `~/Library/Application Support/Harbor/Vault/Harbor.sparsebundle`, created with
  `hdiutil create -encryption AES-256`. That is AES-XTS with 256-bit keys, done by macOS.
  Every store keeps its path, so none of the ~30 sqlite and JSON stores changed.
- **Key.** A random 256-bit key from `SecRandomCopyBytes`, used as the image's
  passphrase. It is passed to `hdiutil` on stdin only, never in argv. It lives only in the
  file-based login keychain, where Harbor keeps its other keys:
  - service `com.harbor.assistant.vault`, account `vault-key-v1`, label `Harbor vault key`;
  - its access list trusts Harbor only, so another program that asks for it gets a
    Keychain prompt. An ad-hoc-signed Harbor is known by its code hash, which changes
    with every update, so after each update macOS asks once for the login keychain
    password before Harbor can open the vault ("Always Allow"). If the key can't be read
    (Deny or Cancel on that prompt, a locked login keychain, or one that no longer opens
    with the login password after a password reset), Harbor's alert offers Try Again,
    Enter Recovery Key… and Quit Harbor. Trusting a helper such as `/usr/bin/security`
    instead would avoid the prompt but let any program read the key;
  - not synchronized to iCloud.

  The data-protection keychain needs a keychain entitlement that an ad-hoc-signed Harbor
  doesn't have, so the key was moved out of it. When the key isn't in the login
  keychain, Harbor still looks in the data-protection keychain under the same service and
  account. Any answer from there other than a key (a build without the entitlement is
  refused, for example) counts as "no key there" and is written to the system log, so it
  never hides the recovery prompt. A key found there is used, and a copy is saved in the
  login keychain so a later build without the entitlement still finds it. The old item
  stays while the vault is on. Turning the vault off deletes the key from the login
  keychain and, on a build with the keychain entitlement, from the data-protection keychain
  too; a build without it is refused there and can't delete it, so it marks the next key
  as new instead (see Turning it off, step 4).

  A new key is read back from the Keychain before anything is encrypted with it. If
  Harbor can't read it back, turning on stops and rolls back, and the new item is
  removed. A key item already there under this service and account is reused as it is,
  and its access list isn't checked: a program running as the person could plant one
  beforehand that trusts every app. Such a program can already read `~/.moe` while
  Harbor runs. When Harbor saves the key where an item already is (the recovery key
  over one that couldn't be read, say), it deletes that item and adds a new one, so the
  new item has the access list above, not the old one's. If the new one can't be added
  after that, the save fails as any other does: turning on rolls back before anything is
  encrypted, and a recovery key opens the vault for this run only, so the next launch
  asks for it again.

  The login keychain is a file, `~/Library/Keychains/login.keychain-db`, protected by
  the login password. Time Machine, Migration Assistant and any copy of the disk carry
  it beside `Harbor.sparsebundle`. Against a backup or disk copy that holds both, the
  vault is only as strong as the login keychain password: whoever holds the copy can
  guess that password offline and then open the vault. FileVault and encrypted Time
  Machine backups are what protect that file.

  The person can view it as a recovery key: 16 groups of four hex characters.
- **Unlock and lock.** The app unlocks the vault at the start of launch, before
  FreshStart, the reset marker or anything else reads `~/.moe`. It locks the vault at
  quit, after the service and engine have stopped. The engine keeps its log and prompt
  cache open in `~/.moe/engine`, so an engine that outlived the service (a backend
  stopped by force before its engine had finished, say) is stopped first: only the
  process `~/.moe/engine/engine.pid` names, proven by its kernel start time, and only
  while the kernel says it runs an executable inside Harbor's bundled engine
  (`Harbor.app/Contents/Resources/engine`), with SIGTERM and then SIGKILL after 5
  seconds. Any program running as the person can write `engine.pid`, so a pid alone
  never gets a process stopped. The engine runs with `/` as its working
  folder, so that never holds the vault. The detach is never forced: if something still
  holds a file, the vault stays open until logout, when macOS detaches it, and Settings
  says so until a later quit locks it.
- **Service guard.** `service/vault.py` refuses to start the service (exit status 76)
  while the vault is on but not unlocked. This stops anything from writing plain files
  into the empty mount-point folder.
  - The app refuses to unlock over a mount point that has files in it. It leaves them
    untouched and says so.
  - The vault's record is a credential root in the tool policy, so a tool can't
    rewrite it without asking.
- **Engine.** Only the bundled engine's models, tens of GB that are not personal data,
  live outside the vault. When the vault turns on, `~/.moe/engine/models` moves, by a
  rename on the same disk, to `~/Library/Application Support/Harbor/engine/models`, and
  the vault record names that folder. The folder is recorded and made even when the
  engine has no models yet, so the models it downloads later land there too.
  `engine_models_dir()` finds the models there.
  Everything else the engine keeps stays in `~/.moe/engine` and is encrypted with the
  rest: its log (`engine.log`, `engine.log.1`), which can hold request text; `base/`,
  with its settings and API key and its prompt cache and logs; and its `home/` and
  `tmp/` (the engine's HOME and TMPDIR). The space check counts all of it.
- **Spotlight.** Harbor writes `.metadata_never_index` on the volume and asks `mdutil`
  to stop indexing it. Neither is checked, and `mdutil` may need an administrator (a
  refusal goes to the log). An index macOS builds anyway is the volume's own, in
  `.Spotlight-V100` at its root, so it is inside the encrypted image. macOS makes that
  folder and `.fseventsd` for root alone; turning on never opens them, and a file of
  that name already in `~/.moe` is refused up front.
- **Overrides.** A `HARBOR_HOME` override (tests, the QA sandbox, development) is
  never the vault.

## Is it post-quantum?

Yes, and without any public-key step that could be broken. The data is encrypted with
AES-256. Grover's algorithm, the best known quantum attack on it, leaves about 128-bit
security, which NIST treats as quantum-safe. The key is random and stays on the Mac in
the Keychain, so there is no key exchange or signature for Shor's algorithm to break.
Wrapping the key with a post-quantum KEM such as ML-KEM or X-Wing would add a
public-key step without making the data any safer. A KEM is worth adding only if the
vault ever needs to be opened by someone else's key, for example recovery to a device
that holds only a public key. See `docs/post-quantum-crypto.md`.

## Turning it on

1. Settings asks once. The request is written to
   `~/Library/Application Support/Harbor/Vault/enable-requested`, and Harbor quits
   normally and reopens.
2. Before the service starts, the next launch does the following. Each step is
   recorded in `vault.json` first.
   1. Create or reuse the key.
   2. Create the image.
   3. Move the engine's models out.
   4. Rename `~/.moe` to `~/.moe-vault-migrating`.
   5. Mount the vault on a new empty `~/.moe`.
   6. Copy with `ditto`.
   7. Verify every folder, link and file. Files are compared by SHA-256, and the copy
      may hold nothing else.
   8. Write the vault's marker.
3. Only then is the vault recorded `active`, and the plain copy is erased. If the
   erase fails, it is retried at every launch until it works.
4. If anything fails before step 3, everything is rolled back at once: the plain
   `~/.moe` comes back, the models come back, and the image and key are removed. A
   crash at any step is rolled back the same way at the next launch. The tests cover
   a crash after each of the eight steps. The rollback itself records `rolling-back`
   before the plain copy moves back, together with the step it replaces and the inode
   number of `~/.moe-vault-migrating`. A rename keeps that number, so a rollback cut
   short after that move finishes at the next launch only when `~/.moe` is that very
   folder, unmounted: the plain copy is back, and the models, image, key and record
   follow. The bare mount point the move-in left at `~/.moe` is another folder, so if
   the plain copy never came back (deleted from outside Harbor, say), the image and key
   are kept: a copy that had been verified (step `copied`) is recorded on and Settings
   says so until its recovery key has been shown there, and anything earlier refuses at
   every launch. The tests cover a cut just
   before and just after that move, and a plain copy gone after it, or copied back.

## Turning it off

1. Settings shows **Turn Off…** while the vault is on and open and no plain copy waits to
   be erased (`erase_pending`), and asks once. The confirmation says that anything put in
   the Trash from inside `~/.moe` (the volume's own `.Trashes`) is deleted with the vault.
   The request is written to `~/Library/Application Support/Harbor/Vault/disable-requested`,
   and Harbor quits normally and reopens.
2. The next launch unlocks the vault as usual and then, before the service starts, checks
   everything first and changes nothing if any check fails. A launch opened with the
   recovery key runs a pending turn-off the same way; if that throws, launch goes back to its
   usual alert (recovery key or Try Again) instead of starting the service. Settings then says why, with "Your
   data is still in the vault":
   - the vault must be open. A locked vault whose key can't be read shows the usual alert
     with Enter Recovery Key…, and the request waits for a launch that opens it;
   - an engine still running from the vault is stopped as at quit, and only Harbor's own
     (the same proof); one Harbor can't prove is its engine refuses;
   - the plain copy sits beside the image until the image is deleted, so the disk the
     home folder is on needs free space for everything in the vault plus 512 MB. The models
     move back by a rename, so they need none, and the folder outside must be on the same
     disk as `~/.moe`: one on another disk is refused, since a copy of tens of GB cut short
     could lose them;
   - the engine's state must be in `~/.moe/engine`: on a Mac whose vault an older Harbor
     turned on, while its state is still in the folder outside, Harbor asks to be opened
     once more first. Models in both `~/.moe/engine/models` and the folder outside are
     never merged; a pipe, socket or device in the vault is refused as when turning on;
   - no plain copy from turning on (`~/.moe-vault-migrating`) or from an earlier try
     (`~/.moe-vault-returning`) is still there or waits to be erased; the message names the
     folder found.
3. Each step is recorded in `vault.json` first, with the state `disabling`, during which
   the service refuses to start with its own sentence and exit status (77: "Harbor is
   still turning off its encrypted vault"; a locked vault is 76). Quit closes a vault still
   mounted in that state, as it does one that is on.
   1. `copying-out`: copy every entry at the volume's root into
      `~/.moe-vault-returning` (0700), files and folders with `ditto`, links as links. The
      volume's own folders (`HarborVault.volumeHousekeeping`: its marker,
      `.metadata_never_index`, `.Spotlight-V100`, `.fseventsd`, `.Trashes`, ...) are never
      opened or copied, so what is in the volume's `.Trashes` is deleted with the image.
      The copy's folder is made first and its inode number recorded before anything is in
      it, so an undo only ever erases that folder (below).
      Verify the copy against the mounted volume as turning on does (every folder, link and
      file, files by SHA-256, nothing else in the copy), and every folder's and file's
      permission bits, extended attributes and ACL, so private files stay private and
      nothing `ditto` carries is lost. A link's own attributes are not compared (the links at
      the volume's root are made anew). Extended attributes macOS adds, rewrites or keeps
      from being copied on its own are left out of the comparison:
      `com.apple.provenance`, `com.apple.quarantine`, `com.apple.lastuseddate#PS`,
      `com.apple.macl` and `com.apple.rootless`, and any name starting
      `com.apple.metadata:kMDLabel_` (Spotlight's own per-volume labels, which it can put on a
      file in the mounted vault at any moment); a `com.apple.FinderInfo` of all zeros counts
      as none. A file that fails is named with what differed (permissions, which extended
      attributes, the ACL) or what couldn't be read. Turning on doesn't compare attributes or ACLs. Then the vault must still be
      mounted on `~/.moe` with the same marker it had at the start: a vault that closed
      meanwhile leaves only its bare mount point, whose copy would be empty and still match.
   2. `copied-out`. Then remove from the copy what only means something with the vault
      on: `.engine-moving-in`, `engine/.moved-in.json` and `engine/.state-moved-in`. A mark
      left in a plain `~/.moe` would let a later vault erase what is outside as stale
      without comparing it.
   3. `cleaned`. Then `models-moving`: the models in the folder outside move into the
      copy's `engine/models` by a rename; then `models-back`. Skipped with no models outside.
   4. Every file and folder of the copy is synced (`fsync`), then the drive's own cache
      (`F_FULLFSYNC`). `~/.moe-vault-returning` must still be the folder with the recorded
      inode number, and the whole comparison of step 1 runs again against the mounted vault,
      so that nothing written into the vault since the first one is lost with the image
      (this reads every file a second time). The only differences allowed are Harbor's own:
      the marks removed in step 2, and with models moved in step 3, the copy's
      `engine/models` (and the `engine` folder that move made, if the vault had none), while
      the vault's own `engine/models` must still hold nothing. Any other difference stops
      the turn-off as a failure does (below), naming the path. The vault's marker is checked
      once more, and the vault is closed (never forced; something still using it stops
      here), then `detached`. A write that lands between this comparison and the close is
      not seen.
   5. Only the folder with that inode number becomes `~/.moe`: the bare mount point is
      removed (only if it is empty apart from `.DS_Store`) and the copy renamed into place.
      The record then says `off`, written in one rename.
4. From `off` the vault is off, and the service reads that record as off. The image and
   the Keychain key (in the login keychain and the data-protection keychain, where an
   earlier build kept it) are deleted, the folder outside removed if nothing is left in
   it, and then the record. What can't be deleted yet is retried at every launch and said
   in Settings, never a reason a launch fails; Turn On… is hidden until it is done, since
   a launch only turns the vault on with no record and no image. An image with no record
   at all (left by hand, say) is never deleted by Harbor, and Settings says why Turn On…
   is missing. A disk too full for even the `off` record: the image is deleted first to make room (the copy in `~/.moe` was checked against it) and the record
   tried again; if that fails too, the record stays at `detached`, never removed, so the
   service waits (status 77) and every launch finishes from it, and Settings asks for free
   space. If the key can't be removed from either place, Harbor writes
   `~/Library/Application Support/Harbor/Vault/new-key-required`, so the next turn-on makes
   a new key instead of reusing it; that file goes only once that turn-on has recorded the
   vault on, so a turn-on that is rolled back (and may not remove its own new key either)
   leaves it for the next. The data-protection keychain refusing a build without the
   keychain entitlement (-34018) counts as a key that may still be there, since an earlier
   build with the entitlement may have kept it there and a later one would read it again:
   that build writes `new-key-required` too, so every turn-off on such a build does. That
   never fails or holds up the rest of the clean-up. The engine's
   state and models are in `~/.moe/engine`, where a Harbor without the vault keeps them
   (`service/vault.engine_dir` and `models_dir` give the default again). Turning it on
   later makes a new image.

A crash or failure part way: before `detached`, the vault is the copy that counts. The
next launch (or the failure at once) moves the models back outside if they had begun to move
(`models-moving` or `models-back`; before that, `engine/models` in the copy is the vault's
own and goes with the copy, and so is an empty `engine/models` a cut right after
`models-moving` left in the copy: it is erased with the copy, with no note), then
erases the plain copy, then records the vault on again and opens it; in that order a disk
too full for the record still loses no copy. Only the folder with the inode number
recorded when the copy's folder was made is taken from or erased, then or at a later
launch (the number stays in the record while that copy waits to be erased). Anything else
at `~/.moe-vault-returning`, or any folder there when the record has no number (one an
earlier build wrote, or a cut right after the folder was made), is left untouched unless
it is empty, and Settings says so; the person deletes it once they have checked it. That
sentence is worked out from the disk each time Settings opens (the vault on, a folder at
`~/.moe-vault-returning`, and no erase of Harbor's own pending), not from the stored note,
so a later note never hides it; Turn Off… stays hidden until the folder is gone. Models
in a folder with no number are still moved back outside, by a rename, as before. Models
that appeared outside meanwhile are never merged with or erased along with the copy: the ones in the copy are moved aside to
`~/Library/Application Support/Harbor/models-kept-from-turning-off` (or `-2`, ...), and
Settings says so. From `detached` on, the verified plain copy is put in place and the image
and key go, but only the folder with the recorded inode number counts: if it has
disappeared by then (deleted from outside Harbor), or something else stands at its name,
the vault, untouched since it was copied, stays on, whatever is there is left alone, and
Settings says so. If the image was already deleted to make room for the `off` record, there
is no vault to go back to: the record stays at `detached` (the service waits, status 77),
nothing is changed, `new-key-required` is written (no clean-up removed the key), and
Settings gives the way out: check that `~/.moe` holds the data (or put it back there),
then delete `~/Library/Application Support/Harbor/Vault/vault.json` by hand and open Harbor
again. With no record and no image, launch does nothing to `~/.moe`, the service reads the
vault as off and starts, the note goes, and Turn On… is offered again (with a new key).
Harbor can't do this itself: it can no longer prove that what is at `~/.moe` is the copy
it checked. Models that had moved into a copy that disappeared are gone with it and
are downloaded again. The tests cover a crash after each step; a cut after the mount point
was removed and after the copy was renamed; the copy gone and another folder in its place;
a vault closed between the checks and the copy; a file added or changed in the vault
between the two comparisons; an extended attribute or ACL lost in the copy; a cut right
after the copy's folder was made and one leaving an empty `engine/models` in the copy; a
folder at `~/.moe-vault-returning` that isn't the copy (and a record with no number); the
copy missing after the image was deleted to make room; a record that can't be written
during the undo; models in both places during the undo; an image that can't be deleted;
and a key that can't be removed.

What was left outside when the vault is turned off (an older Harbor's leftovers, what was
kept from it) stays there; nothing reads it, it stays a credential root in the tool policy,
and Reset Harbor deletes what was kept (see Limits). An older Harbor never erases
`~/.moe-vault-returning`: a turn-off undone part way whose copy couldn't be erased yet, and
then opened by an older build, leaves that plain copy beside the vault. The older build
marks the erase as done, so a Harbor with Turn Off doesn't erase it later either, and Turn Off…
stays hidden until it is deleted by hand.

Older builds: a Harbor without Turn Off that finds an `off` or `disabling` record can't read
it, so its service refuses to start until a build with Turn Off has opened once and finished
(or undone) the turn-off. Older builds ignore `new-key-required`.

## Macs whose vault an older Harbor turned on

An older Harbor moved the whole engine folder out of the vault, so the engine's log,
`base/`, `home/` and `tmp/` stayed in plain files in
`~/Library/Application Support/Harbor/engine`. At the next start, the service the app
launched moves them in (`move_engine_state_in` in `service/vault.py`), right after the
reset pass and before anything finds the engine's folder:

1. It does nothing unless the vault is on and unlocked (its volume mounted on `~/.moe`
   with its marker) and the folder outside is Harbor's own real folder, not a link, and
   none of the engine's entries in it, nor `base/cache` or `base/logs`, is a link (the
   engine would go on writing through it). It also waits, for a later start, while an
   engine may still run from there, or when either disk lacks the space for a second
   copy plus 512 MB.
2. It copies the engine's own entries (`base`, `home`, `tmp`, `engine.log`,
   `engine.log.1`, `engine.pid` and its three small records) into
   `~/.moe/.engine-moving-in`, links as links, and compares every file by SHA-256. That
   copy holds the engine's key, so like the engine's settings it is a credential root:
   a tool asks before it reads or writes there.
3. It writes into the copy a note of what it copied (`.moved-in.json`: every folder, link
   and file of those entries, with each file's size and SHA-256) and a mark that the state
   was moved in (`.state-moved-in`, which names only those entries), and renames the copy
   to `~/.moe/engine` in one step.
4. Only then does it delete those entries outside that are still the copy it made, and
   then the note (kept while anything is left, below). The mark stays.

Models, and anything else in the folder outside, are never moved or deleted. A start
cut short before step 3 leaves the folder outside untouched, and the engine keeps using
it; the next start throws the unfinished copy away and begins again. A start cut short
after step 3 uses the copy inside, and the next start finishes the deleting from the
note, but only of what is still the copy moved in. Before that start, an older Harbor or
its engine may run and write the folder outside again (new settings and a new key, a
longer log, files the move never saw), while the engine in the vault goes on rewriting its
own pid file, log, settings and prompt cache there. So each of the engine's entries
outside is deleted only when every folder, link and file in it is in the note, of the same
kind, link target, size and SHA-256. What the cut already deleted doesn't count against
it, and nothing in `~/.moe/engine` is compared. An entry holding anything else is left
whole (all of `base/`, say, for a new `base/settings.json`), the service's log names what
differs as a warning at every start, and the note stays: without it, the next start would
take the mark alone as proof and erase that entry as a stale copy (below). It stays until
those entries are deleted by hand, once nothing in them is needed; the next start then
removes the note. Nothing is deleted while an engine may run from the folder outside, and
that is asked again right before deleting, since comparing can take a while. A note an
earlier build of this move wrote holds names only, and one that can't be read is taken to
name every one of them, with no record:
an entry outside is then deleted only when `~/.moe/engine` holds every folder and file of
it as it is (the comparison below). As on the mark, `base/` outside is also left while
`~/.moe/engine` has no settings file of its own (the folder in the vault was emptied by
hand), and an entry that appears outside while the rest is compared keeps the note for the
next start. Apart from that, the note is stricter than the mark: once the note is gone,
what an older Harbor writes outside is cleared away on the mark (below), its changed
settings kept rather than erased. A write that lands outside between an entry's comparison
and its deletion is not seen.

If `~/.moe/engine` already exists without a note, the engine uses the folder in the
vault, and nothing is moved into it or merged with it. The engine never reads the folder
outside again, but the engine's entries there are cleared away only once they are proven a
stale copy:

- `~/.moe/engine` carries the mark of a move (an older Harbor ran after this one moved
  the state in, say, and wrote it all outside again). The mark is never checked again,
  and `rm -rf ~/.moe/engine/*` leaves it in place, so while the folder outside holds
  `base/settings.json` and `~/.moe/engine` has no `base/settings.json` of its own, the
  mark proves nothing: the file outside may be the only copy of the engine's settings
  and key, and the outcome names it as missing there. The engine writes its own at its
  next start, and from then on the mark counts again. What the older Harbor wrote may hold
  settings, a key or per-model settings the person changed while using it, so on the mark
  an entry is erased only where `~/.moe/engine` holds every folder and file of it as it is
  (the comparison below; `base/cache` and `base/logs` left out), or where it holds nothing
  the person set: the log, `engine.pid`, `tmp/`, and `base/cache` and `base/logs`. Every
  other entry that differs (`base/` with its settings and key, `home/`, the three records)
  is kept: renamed, never copied, into a new folder named for the date and time in
  `~/Library/Application Support/Harbor/engine/kept-from-an-older-harbor/`, both folders
  private (0700), once its prompt cache and logs are erased. Nothing reads that folder as
  the engine's state, and Harbor never erases it on a later start or on turning the vault
  off; only Reset Harbor deletes it. The service's log names what was kept as a warning,
  and it can be looked through and deleted by hand. It is a credential root in the tool policy, as the engine's
  own key is. A link at that name is never followed: the entry then stays where it is and
  is tried again at the next start; or
- `~/.moe/engine` holds every folder and file of those entries, at the same place, a
  file with the same size and SHA-256, as the move compares them. A link outside is
  never matched this way, so only the mark proves such a copy stale: it could only be
  matched by a link in `~/.moe/engine`, and any link there stops every erase (below).
  A file only in `~/.moe/engine` doesn't count against it, since the engine goes on
  writing there; one missing there, or different, does. Kinds and sizes are compared
  first, the log, pid file and records before `base/`, `home/` and `tmp/`, and a file
  is read for its SHA-256 only once every size matches, so the comparison that repeats
  at every start while the state stays outside usually stops at a log or pid file the
  engine has rewritten without reading the prompt cache. The mark is written before
  anything is erased, so an erase cut short finishes at a later start even after the
  engine has written over its copy. Since comparing can take a while, whether an engine
  may run from the folder outside is asked again once the mark is written; if one may,
  or the question fails, nothing is erased and that mark is taken away again, so a later
  start compares afresh instead of erasing what the engine wrote meanwhile.

Otherwise `~/.moe/engine` was made some other way (by hand, by a script, or by an engine
that started on an empty folder there), and the folder outside may hold the only copy of
the engine's settings, API key and per-model settings. It is left where it is, in plain
files, and every start says so in the service's log as a warning, naming the first entry
the folder in the vault lacks or holds differently. Those entries can be deleted by hand
once nothing in them is needed.

Once the state outside is proven stale and no engine may run from there (asked again right
before erasing, on the mark too, so an engine that started since the first question, before
it wrote its pid file, stops the erase), every one of the engine's entries left there is
erased, apart from what the mark keeps (above): on the comparison, its log and prompt
cache, and also `base/settings.json` with the old API key, `home/`, `tmp/`, `engine.pid`
and the three records. A link is removed as a link, never followed (and kept as a link),
and models are never touched. What can't be erased or kept is named in the service's log
and tried again at the next start ("still to erase" or "still to clear"); a dated folder that
nothing could be moved into is removed again. An entry that appears outside while the rest
is compared is never erased or kept at that start: it is named, and compared at the next.
Only a
real folder at `~/.moe/engine` counts: if
it is a link (to the folder outside, say), not a folder, or the folder outside itself,
the engine may be running on the folder outside through it, so nothing there is moved
or erased, and a note seen through it is ignored. The same holds while one of the
engine's entries in `~/.moe/engine` (`base`, `home`, `tmp`, ...) is a link, or holds any
link further down, wherever it points (another letter case or `/System/Volumes/Data`
reaches the same files by another spelling), while anything there can't be read, or
while `~/.moe/engine` itself lies in the folder outside: nothing outside is erased, and
a note stays for a later start. Harbor makes no link there (`base/` holds settings,
per-model settings, the prompt cache and logs; `home/` and `tmp/` the engine's own
files), so only one made by hand stops the erase. Each outcome is written to the
service's log.

An older Harbor recorded the folder outside only when it moved an engine folder there,
so a vault it turned on before the engine's first start names none. Harbor reads such a
record as the app's own folder outside, and every download from now on goes there.
Models the engine downloaded into the vault before this are never moved or deleted:
while `~/.moe/engine/models` holds any, the engine lists it after the folder outside
(`engine_model_dirs()`), and setup and the download checks look there too, so none of
them is downloaded again. A copy there counts only while it passes the check (complete,
and, for a pinned model, no file known to differ). An incomplete or differing copy is
left alone: the check, Retry and the download all use the folder outside, where a fresh
copy lands. Settings › Advanced lists `~/.moe/engine/models` last, as one of Harbor's
own folders titled "Left in the vault (not used for downloads)", so such a copy can be
found and deleted by hand; only the first row is "Harbor's downloads".

APFS and SSDs give no secure overwrite. The erased plain files are freed, not shredded,
and Time Machine and local snapshots taken before the vault was on still hold them. With
FileVault on, which is the macOS default, those freed blocks are encrypted too.

## Recovery

The recovery key opens the vault on any Mac. Without it, the data can't be opened on
another Mac, or after a login password reset that makes a new login keychain (or
leaves the old one locked with a password nobody remembers): the key lives in that
keychain, so it can be lost on the same Mac too. If the Keychain item is missing at
launch, for example after moving to a new Mac, Harbor asks for it, unlocks, and puts
the key back in the Keychain. If the item is there but can't be read (a denied prompt,
a locked login keychain) or no longer opens the vault, the alert at launch offers
**Enter Recovery Key…** beside Try Again, with the same result. A recovery key that
opened the vault but couldn't be saved in the Keychain still opens it for this run; the
next launch reads the Keychain again. Quit Harbor on any of Harbor's alerts locks the
vault before Harbor exits, as a quit does (never forced): the vault's own alerts at
launch, the one for another program on Harbor's port, and the one saying Harbor isn't
using its service. Reset Harbor locks it the same way before it reopens Harbor, so a
reopen that fails leaves it locked unless something still holds it, as at quit; the
reopened Harbor unlocks it before it reads the reset marker. **Without the Keychain item and the recovery key, the data cannot
be opened.**

## Limits and follow-ups

- While Harbor runs, the files are readable to the person's own user account, as with
  FileVault. The vault protects the data at rest, in backups, and from anyone who copies
  the disk or the image while Harbor is closed. Against a backup or disk copy that also
  holds `~/Library/Keychains`, it is only as strong as the login keychain password (see
  Key); FileVault and encrypted Time Machine backups are what protect that file.
- Turning off assumes no Harbor service is still running from a crashed launch, as the
  move-in does: a leftover service that writes during the copy fails the check, which
  undoes the turn-off; a write landing after the check is lost with the image. While the
  plain copy waits in `~/.moe-vault-returning`, Time Machine or a local snapshot may
  capture it, and once the vault is off `~/.moe` is plain files again, as before it was
  turned on. The image's freed blocks are not shredded (see the note on APFS above).
- Reset Harbor erases the data inside the vault and leaves the vault on. The vault's
  marker and `.metadata_never_index` stay as they are. macOS's own folders at the root
  of the volume stay too, since macOS needs them, but are emptied, since each can hold a
  copy or a trace of what Harbor wrote (`service/harbor_reset.VOLUME_HOUSEKEEPING`):
  `.Trashes` (the person's own folder in it is emptied; macOS lets an account reach
  only that one), `.TemporaryItems` (copies apps make while they save),
  `.DocumentRevisions-V100` (earlier versions), `.Spotlight-V100` (the index; its
  `VolumeConfiguration.plist` stays) and `.fseventsd` (the log of changed paths; a
  `no_log` file stays). Links are removed as links, never followed, and another file
  system is never entered. What can't be deleted there is never moved aside and is
  said at once, and so is a folder of the person's own that can't even be listed. With
  the vault attached with owners on, macOS is expected to keep `.fseventsd`,
  `.Spotlight-V100` and `.DocumentRevisions-V100` as root's, which the person's account
  can't list (seen for `.Spotlight-V100` on a real vault; the reset itself is not yet
  checked on one). A folder of another account's that
  can't be listed, and entries of another account's that can't be deleted from a
  folder that can, are out of the reset's reach rather than a failure: the reset
  doesn't say it couldn't finish, since nothing the person could do in Harbor would
  reach them. With the vault on, what they hold stays encrypted in the vault; in a
  `~/.moe` without the vault, they are simply left alone. The reset also erases the
  engine's log and prompt cache in `~/.moe/engine` and in the folder outside the
  vault, where a Mac whose vault an older Harbor turned on may still have them. A
  plain copy left from turning the vault on (`~/.moe-vault-migrating`, which the app
  erases at every launch), or from a turn-off that was undone (`~/.moe-vault-returning`),
  is outside `~/.moe`, so a reset never erases it; while one is still there, the reset
  says so and names that folder. Both plain copies are credential roots in the tool
  policy, as are the engine's settings and `home/` in the app's own folder outside
  (`~/Library/Application Support/Harbor/engine`), with or without a vault record. The
  reset does delete `kept-from-an-older-harbor` in that folder (for good, never moved to a
  trash), and says so when it can't.
- An engine still running at quit holds the vault open. Harbor stops the one it
  launched before it locks; a process it can't prove is that engine (one running from
  anywhere but `Harbor.app/Contents/Resources/engine`, a developer checkout's engine
  included), or anything else still using `~/.moe`, keeps the vault open and readable to
  the person's account until logout, and Settings says so.
- The move-in assumes no Harbor service is still running from a crashed launch. A
  leftover service that keeps writing during the copy fails the SHA-256 check, which
  rolls back. A write landing after the check is lost with the plain copy.
- The service checks the vault only at startup. If the volume is ejected by force while
  Harbor runs, later writes land in the bare mount point. The next launch then refuses to
  unlock over them and says so.
- While the plain copy waits in `~/.moe-vault-migrating`, Time Machine or a local
  snapshot may capture it, just as they captured `~/.moe` before.
- Turning on is refused, with nothing changed, when `~/.moe/engine` or its `base`,
  `home`, `tmp`, `engine.log`, `engine.log.1`, `base/cache` or `base/logs` is a link
  (what the engine writes would stay behind it in plain text); when `~/.moe` holds a
  pipe, socket or device (`ditto` would wait on a pipe forever); when the folder outside
  is a link or not the person's own; or when a `models` folder is already in the folder
  outside (two model folders are never merged). The one exception is a socket in the
  engine's TMPDIR (`~/.moe/engine/tmp`), which an engine stopped by force leaves behind:
  it holds no data, so it is removed before that check instead of refusing.
- If the plain copy disappears after the copy into the vault was verified, the vault
  is simply recorded on. If it disappears earlier, Harbor refuses and keeps the image.
  The same holds while a rollback is cut short. Before refusing, Harbor locks a half-made
  vault still mounted on `~/.moe` (a crash after it was attached, say), never by force,
  so that copy isn't left open with Harbor closed. The image and key are deleted only when
  the plain copy is in `~/.moe`: it never left, the rollback just moved it back, or
  `~/.moe` is the very folder that waited beside it. An image or key that existed before
  turning the vault on is never deleted. Harbor never checks that the plain copy is still
  whole, so if turning on stops after the copy into the vault was verified but before the
  vault is recorded on (a crash, say), and something outside Harbor then deletes some but
  not all of `~/.moe-vault-migrating` before Harbor opens again, the next launch rolls
  back to what is left and deletes the image and key, and the deleted files are lost.
- The engine's prompt cache (`base/cache`) is inside the vault. Harbor caps it at 2 GB
  (`service/omlx_cache.ensure_cap` at every service start, and the settings the engine's
  first start gets) and sweeps files older than 7 days, so it never follows the image's
  own free space (up to 256 GB) the way oMLX's "auto" size would. A prompt cache or log
  folder chosen in the engine's own admin page (such as `cache.ssd_cache_dir` in
  `base/settings.json`) is used as chosen: outside `~/.moe`, the engine writes there in
  plain files, and a reset doesn't erase it.
- A copied recovery key is cleared from the clipboard after a minute.
- The native contract (`scripts/test_vault_contract.sh`, real disk images) runs in
  the macOS 26 CI job, not in Simulation QA. Simulation QA's sandbox cannot attach
  disk images.
