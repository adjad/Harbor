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
  login Keychain's data-protection side:
  - service `com.harbor.assistant.vault`, account `vault-key-v1`;
  - readable after the first unlock following a restart;
  - not synchronized to iCloud.

  The person can view it as a recovery key: 16 groups of four hex characters.
- **Unlock and lock.** The app unlocks the vault at the start of launch, before
  FreshStart, the reset marker or anything else reads `~/.moe`. It locks the vault at
  quit, after the service and engine have stopped. The detach is never forced: if
  something still holds a file, the vault stays open until logout, when macOS detaches
  it.
- **Service guard.** `service/vault.py` refuses to start the service (exit status 76)
  while the vault is on but not unlocked. This stops anything from writing plain files
  into the empty mount-point folder.
  - The app refuses to unlock over a mount point that has files in it. It leaves them
    untouched and says so.
  - The vault's record is a credential root in the tool policy, so a tool can't
    rewrite it without asking.
- **Engine.** The bundled engine's data, tens of GB of models, is not personal data.
  When the vault turns on it moves, by a rename on the same disk, to
  `~/Library/Application Support/Harbor/engine`. `engine_data_dir()` finds it there
  through the vault record.
- **Spotlight.** The volume carries `.metadata_never_index`, and indexing is turned
  off for it. Otherwise the system's index would keep a plain copy.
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
   3. Move the engine out.
   4. Rename `~/.moe` to `~/.moe-vault-migrating`.
   5. Mount the vault on a new empty `~/.moe`.
   6. Copy with `ditto`.
   7. Verify every folder, link and file. Files are compared by SHA-256, and the copy
      may hold nothing else.
   8. Write the vault's marker.
3. Only then is the vault recorded `active`, and the plain copy is erased. If the
   erase fails, it is retried at every launch until it works.
4. If anything fails before step 3, everything is rolled back at once: the plain
   `~/.moe` comes back, the engine comes back, and the image and key are removed. A
   crash at any step is rolled back the same way at the next launch. The tests cover
   a crash after each of the eight steps.

APFS and SSDs give no secure overwrite. The erased plain files are freed, not shredded,
and Time Machine and local snapshots taken before the vault was on still hold them. With
FileVault on, which is the macOS default, those freed blocks are encrypted too.

## Recovery

The recovery key opens the vault on any Mac. If the Keychain item is missing at
launch, for example after moving to a new Mac, Harbor asks for it, unlocks, and puts
the key back in the Keychain. **Without the Keychain item and the recovery key, the
data cannot be opened.**

## Limits and follow-ups

- While Harbor runs, the files are readable to the person's own user account, as with
  FileVault. The vault protects the data at rest, in backups, and from anyone who copies
  the disk or the image while Harbor is closed.
- There is no "turn off" yet. Turning it off would move the data back out and delete
  the image.
- Reset Harbor erases the data inside the vault and leaves the vault on.
- The move-in assumes no Harbor service is still running from a crashed launch. A
  leftover service that keeps writing during the copy fails the SHA-256 check, which
  rolls back. A write landing after the check is lost with the plain copy.
- The service checks the vault only at startup. If the volume is ejected by force while
  Harbor runs, later writes land in the bare mount point. The next launch then refuses to
  unlock over them and says so.
- While the plain copy waits in `~/.moe-vault-migrating`, Time Machine or a local
  snapshot may capture it, just as they captured `~/.moe` before.
- If the plain copy disappears after the copy into the vault was verified, the vault
  is simply recorded on. If it disappears earlier, Harbor refuses and keeps the image.
  An image or key that existed before turning the vault on is never deleted.
- A copied recovery key is cleared from the clipboard after a minute.
- The native contract (`scripts/test_vault_contract.sh`, real disk images) runs in
  the macOS 26 CI job, not in Simulation QA. Simulation QA's sandbox cannot attach
  disk images.
