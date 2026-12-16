# Credentials, vault, permissions, trust

This file covers how Harbor on Linux keeps its secrets, proves that the shell and the service are
who they say they are, encrypts `~/.moe` on request, tells the user what Harbor can reach, and signs
what it ships. The outcome: the process-trust and credential-handoff code carries over almost
unchanged, secrets move to the Secret Service with an encrypted-file fallback, the vault becomes a
gocryptfs mount, and every macOS permission prompt is replaced by an honest statement of what Linux
does and does not gate.

Cross-cutting decisions (transport, platform layer, packaging, milestones) are in
[../DESIGN.md](../DESIGN.md). Section numbers below refer to that file.

## Today on macOS

The Swift app starts the Python service as its child and is the only thing that talks to it.

- **Launch and handoff.** `app/Sources/HarborApp/BackendManager.swift` makes a 256-bit per-launch
  app key (memory only) and a launch nonce, then writes one frame to the child's stdin pipe:
  `HRBRCP1\n`, a big-endian u32 length, and JSON (version, pid, uid, role, generation, credentials,
  app key), at most 4096 bytes for the whole frame. `service/credential_pipe.py` checks that fd 0
  is a FIFO with the expected device and inode, owned by this uid, read-only, that pid, uid and
  role match, and that the JSON has exactly the expected keys. `service/config/credentials.py`
  runs this at import and also requires the frame's `generation` to equal the
  `HARBOR_CREDENTIAL_GENERATION` environment variable. Nothing secret is in argv or the
  environment.
- **Trust in the port.** Before each request `BackendTrust.swift` lists the listeners with `lsof`,
  reads each pid's start time and executable path through `libproc`, and compares them with the
  launch receipt. It then calls `/identity` and requires the same nonce. Only then does it attach
  `X-Harbor-App-Key`. `service/local_http.py` (`AppKeyGuard`) rejects every route except
  `/identity` and `/health` without the key, and applies Host, Origin and Sec-Fetch rules. The TCP
  connection itself is not authenticated; the code calls this gap N7.
- **Parent and caller proof.** `service/parent_watch.py` stops the service when its parent is not an
  executable named `Harbor` or `HarborApp`. `service/harbor_reset.py` and
  `service/inference/local_peer.py` prove "the caller is the parent app" by parsing Darwin kernel
  structures through `libproc`. The browser bridge is owned by the app: it listens on a private Unix
  socket and checks the connecting peer with `LOCAL_PEERTOKEN` and a code-signature requirement
  (`BrowserBridge.swift`). `service/browser/host.py` is only the client of that socket and checks
  that the app is on the other end with `LOCAL_PEERCRED` and `LOCAL_PEERPID`. It never listens.
- **Secrets.** Provider keys, Study keys, Google refresh tokens, the vault key and bridge keys are
  in the macOS Keychain under `com.harbor.*` services. The app writes with `SecItemAdd`; the service
  reads by running `/usr/bin/security find-generic-password -w`. Engine and Mac-mini keys have
  access lists pinned to named helper binaries. `SECURITY.md` accepts that any process of the same
  user can read these through `security`.
- **Vault.** Opt-in. `~/.moe` becomes the mount point of an `hdiutil` AES-256 sparse bundle. The
  key is 256 random bits in the Keychain, shown once as a recovery key. A step-recorded migration
  (`vault.json`, schema 1) copies, verifies every file by SHA-256, and rolls back after a crash.
  The service exits with status 76 while an active vault is locked (`service/vault.py`). Settings'
  Turn Off… copies the data back to a plain `~/.moe`, verifies it, then deletes the image and key
  (see `docs/vault.md`, "Turning it off"). Code: `app/Sources/HarborApp/HarborVault.swift`, `docs/vault.md`.
- **Permissions.** `Permissions.swift` and `NotchPermissionPage.swift` ask macOS for Calendar,
  Reminders, Contacts, Notifications, Microphone, Screen Recording, Accessibility, Automation
  (Mail, Notes, Messages) and Full Disk Access, and send the user to System Settings when refused.
- **Signatures.** ML-DSA-65 and an older RSA scheme sign Mac-mini offline runtime statements only
  (`infra/mac-mini/artifact_signature.py`). Apple code signing gives the Keychain, bridge and engine
  checks their identity.
- **Files.** `~/.moe` (0700, files 0600) holds the data. The backend log and the bridge sockets
  sit in the per-user `$TMPDIR`, which is private on macOS.

## Decisions

| Feature | macOS today | Linux | State |
|---|---|---|---|
| Per-launch app key and credential pipe | `HRBRCP1` frame on stdin | Same frame and checks, plus a new field (`parent`) that needs one edit to the key set in `credential_pipe.py`; new writer in the shell | works |
| Local API guard (`AppKeyGuard`, Host/Origin rules, gateway key) | Pure ASGI | Unchanged. The shell sends `Host: 127.0.0.1:8765` over the Unix socket, which the guard already accepts | works |
| Backend trust gate | `lsof` + `libproc` + `/identity` | Unix socket, listening fd passed to the child, `SO_PEERCRED`, launch receipt from `/proc` | works |
| Single instance | Port check | `Gio.Application` name plus an `flock` on the runtime dir | works |
| Parent watch | Parent exe named `Harbor` | Pid, start time and boot id from the launch frame (version 2); the service sets `PR_SET_PDEATHSIG` itself, re-checks `getppid()` and keeps the one-second poll | works |
| Reset caller proof | `libproc` socket tables | `SO_PEERCRED` on the Unix socket | works |
| Provider (cloud) API keys | Keychain via `security` | Secret Service; encrypted file when none | works with a limit |
| Study connector key | Keychain, ACL to Harbor | Secret Service item `com.harbor.study`; same fallback | works with a limit |
| Google refresh tokens | Keychain, `gmail.json` fallback | Secret Service; encrypted file instead of plain `gmail.json` | works with a limit |
| Engine key and credential generation | Keychain ACLs, generation file | Per-launch key; generation file and quarantine kept | works with a limit |
| Browser bridge credentials and peer check | Keychain keys, code signature | Loopback port, HMAC frames, pairing code, per-activation key in memory | works with a limit |
| Encrypted vault | `hdiutil` sparse bundle | gocryptfs on `~/.moe`, key in the keyring | works with a limit |
| Vault in Flatpak, containers, no `fuse3` | n/a | Row says "not available here" | hidden when unavailable |
| Permissions page | TCC prompts | Three tiers: reach, portal-gated, detected | works with a limit |
| Calendar, Reminders, Contacts access | EventKit, Contacts framework | "Connect an account" rows; no OS permission | works with a limit |
| Notifications | `UserNotifications` | Notification server on the bus; portal in Flatpak | works with a limit |
| Microphone | TCC prompt | Capture source exists; Harbor is the only gate | works with a limit |
| Screen capture ("Look") | Screen Recording prompt | Screenshot portal; `grim` on wlroots; direct on X11 | works with a limit |
| Reading windows | Accessibility | Read-only AT-SPI | works with a limit |
| Synthetic input (click, type for the user) | Accessibility | Not offered on Wayland; X11 opt-in not in v1 | later |
| Global hotkey consent | None | GlobalShortcuts portal, `XGrabKey`, or compositor binding | works with a limit |
| Reset Harbor | `tccutil`, Keychain deletes | Secret Service and file deletes, XDG dirs, autostart file | works |
| Shell and skill sandbox | `sandbox-exec` | `harbor-jail`: bubblewrap (Form A), else Landlock plus seccomp (Form B), else refuse and ask per shell command | works with a limit |
| Grants, audit log, private-file helpers | `~/.moe` files | Unchanged; start-up self-test on the vault mount | works |
| Engine process trust | `lsof`, `csops`, Team ID | Harbor-spawned child, own socket, `/proc` checks | works with a limit |
| Launch at login | ServiceManagement | XDG autostart; Background portal in Flatpak | works with a limit |
| State on disk | `~/.moe`, `$TMPDIR` | `~/.moe` kept; sockets and per-launch tokens under the runtime directory, logs under `$XDG_STATE_HOME/harbor`, shell preferences in `$XDG_CONFIG_HOME/harbor/shell.json` | works |
| Release signing | Apple code signing | OpenPGP-signed repositories and tarball, SHA-256 sums, CI provenance | works |
| Keychain ACL layer for engine and Mac-mini keys | `SecAccess` | None | dropped |
| Mac-mini keys and ML-DSA/RSA publisher signing | CryptoKit helper, `openssl` | Not ported | dropped |
| Full Disk Access probe, reopen prompt | `AccessProbe`, `PrivacyRelaunch` | None | dropped |
| Automation permission and answer cache | Apple Events | None | dropped |
| TCC reset, stale-grant logic, relaunch after grant | `tccutil` | None | dropped |
| Legacy `com.wisp.*` copy-forward, shared Google token adoption | Keychain | None | dropped |
| Safari bridge | Safari extension | Chromium family and Firefox only | dropped |

## How

### Credential handoff

Keep the frame as it is, with two additions, and raise its version to 2. The reading code uses only `fstat`, `fcntl`,
`select` and `os.read`, which are POSIX, but it rejects any JSON whose keys are not exactly
`version, pid, uid, role, generation, credentials` (plus `app_key` for the primary service). The
two new fields below need one edit to that key set in `service/credential_pipe.py` and a test for
each. The pipe checks, the 4096-byte cap and the 64-hex rules for the app key and `generation` stay.

- The shell creates an anonymous `pipe(2)`, spawns the service with the read end as fd 0, and sets
  `HARBOR_CREDENTIAL_PIPE=v1:<st_dev>:<st_ino>` from `fstat` on the read end.
- The shell also sets two environment variables the Mac app sets in `BackendManager.swift`:
  `HARBOR_CREDENTIAL_GENERATION`, equal to the frame's `generation` (`absent`, or the 64 hex digits
  in `~/.moe/.credential-generation`), and `HARBOR_LAUNCH_NONCE`. Without the first, the service
  refuses the frame (`Native credential pipe unavailable`). Without the second, the parent watch
  never starts and `/identity` has no nonce to echo.
- It writes `HRBRCP1\n`, `struct.pack('!I', len(json))`, then the JSON. Maximum 4096 bytes for the
  whole frame, header included, which is also Linux `PIPE_BUF`, so the write is atomic.
- The app key is 32 bytes from `os.urandom` (`getrandom(2)`), sent as 64 lower-case hex digits and
  held in memory only.
- SIGPIPE is ignored in the shell (the Mac used `F_SETNOSIGPIPE`). Python already ignores it.
- The frame carries no key for the encrypted-file secret store. The person types its passphrase once
  the service is up (see below).
- New frame field `parent`, which is what frame version 2 carries: the shell's pid, start time and
  boot id (see "Parent watch"). The service refuses a version 1 frame on Linux.
- Both processes call `prctl(PR_SET_DUMPABLE, 0)` at start-up in release builds. A process that is
  not dumpable cannot be attached with `ptrace` by a same-user process that lacks
  `CAP_SYS_PTRACE`, even with Yama `ptrace_scope` at 0, and most of its `/proc/<pid>` files become
  root-owned. Debug builds skip it so core dumps still work. It is defence in depth:
  `SECURITY.md` already says same-user programs are inside the boundary, and the keyring is open
  to them anyway. Side effect, which the trust gate below has to respect: the same rule stops the
  shell from reading `readlink /proc/<service pid>/exe` and listing `/proc/<service pid>/fd`
  (both need the ptrace access check), and stops the service doing the same to the shell.
  `/proc/<pid>/stat` is still readable.
- The shell is written in Python, not Swift, so a conformance test vector (one frame, byte for
  byte) ships with the service tests.
- The launcher creates `~/.moe` with mode 0700 before the first service start.
  `service/config/quarantine.py` (called from `credentials.py`) requires uid ownership and
  `mode & 022 == 0` on an existing `~/.moe` and quarantines the credentials otherwise. Most Linux
  distributions default to umask 0002, so a `~/.moe` made by a plain `mkdir` is mode 0775 and
  would trip it. A missing directory is fine (`absent`).

### Local API guard

`service/local_http.py`, `service/gateway_link.py` and `service/phone_gateway/` stay as they are.
The gateway key stays at `~/.moe/phone_gateway/gateway-link.key` (0600, `O_NOFOLLOW`).

Requests that arrive over the Unix socket have no meaningful Host header, but the guard's Host rule
(`LocalOriginGuard`) accepts only `127.0.0.1`, `localhost` and `[::1]` and answers 403 to anything
else. So the shell sends a fixed `Host: 127.0.0.1:8765` on the Unix socket and the guard needs no
change. (A name such as `harbor.local` would be refused.) The Host, Origin and Sec-Fetch checks
therefore apply to both listeners; on the socket they do nothing useful, and the 0700 directory
is what limits who can connect. The app key is required on both; it is what tells "Harbor's
shell" from "another process of the same user".

### Backend trust gate

Transport and permissions are decided in section 3 of the main design. What this subsystem adds:

1. The shell makes `$XDG_RUNTIME_DIR/harbor` (0700, `lstat`-checked for uid and mode), binds and
   listens on `backend.sock`, and passes the listening descriptor to the service. The service is
   started from a Python entry point that builds `uvicorn.Config(fd=<N>, http=<protocol subclass>)`
   (not `python -m uvicorn`). In uvicorn's source `fd` wraps the
   descriptor as an `AF_UNIX` stream socket, so a pre-bound Unix socket is what it expects. Only
   the holder of the inherited descriptor can accept, so the shell knows the peer is its own child
   by construction.
2. The service reads `SO_PEERCRED` (`struct.unpack('iII', ...)`: pid, uid, gid) and requires the
   same uid. Where the kernel has `SO_PEERPIDFD`, it is preferred over the pid because it cannot
   be reused. uvicorn gives an ASGI app no socket: for a Unix socket `scope["client"]` is `None`.
   So the per-connection read is done by the protocol subclass passed as `http=`, which reads
   `SO_PEERCRED` from the transport socket and puts it where the app can read it; see "Not yet proven".
3. The launch receipt replaces the Mac's `lsof` and `libproc` reads. It holds the child's pid,
   `/proc/<pid>/stat` field 22 (start time, in clock ticks since boot) and the contents of
   `/proc/sys/kernel/random/boot_id`. Parse `stat` up to the last `)` because the command name can
   contain spaces and brackets. Start time is only an identity together with the boot id. Where
   `pidfd_open(2)` exists (Linux 5.3 and later) the shell opens a pidfd for the child at spawn and
   uses it instead. The receipt has no `readlink /proc/<pid>/exe`: the service sets
   `PR_SET_DUMPABLE` to 0, and the ptrace access check then refuses the shell that read. The shell
   already knows which file it launched; the `/identity` nonce is the proof that the process
   behind the socket is that program.
4. Keep the pure Swift-side decisions as ported Python: `BackendTrust.decide`,
   `BackendOwnership.verdict`, `PortGuard.verdict`. Only the readers of kernel facts change.
5. `/identity` (`service=harbor-backend`, `mode=production`, same nonce) stays as the second proof.
6. Do not use `lsof` or `ss -p`. `lsof` is not installed on Arch or minimal images and each call is
   a fork.

The optional `127.0.0.1:8765` listener is off by default and is turned on by pairing a phone or by
a developer setting. It cannot be checked
the old way. That check reads `/proc/net/tcp` and `/proc/net/tcp6` for state `0A` on the port and
finds the socket inode under `/proc/<pid>/fd`, but listing another process's `fd` directory needs
the ptrace access check, which fails against the non-dumpable service. When the shell starts the
service, the shell binds the loopback socket too and passes it as a second inherited descriptor
(the service then calls `Server.serve(sockets=[unix, tcp])`, which uvicorn accepts for any socket).
Nothing else can then hold the port. When a developer starts the service by hand there is no
shell and no check, as on the Mac. N7 (the TCP connection is not authenticated) stays open for that
listener only.

The health probe on the Unix socket needs a timeout. The shell holds the listening descriptor, so
`connect()` succeeds even if the child has died.

### Single instance

`Gio.Application` with the app's reverse-DNS id gives the session-bus name and
`org.freedesktop.Application` (`Activate`, `Open`, `ActivateAction`). `harbor ctl toggle` calls
`ActivateAction('toggle')`. As a backstop for sessions with no session bus (SSH, minimal window
managers), the shell also takes `LOCK_EX | LOCK_NB` on `$XDG_RUNTIME_DIR/harbor/app.lock`, opened
with `O_NOFOLLOW`. If the lock is held, the second launch activates the first and exits. The
`.desktop` file sets `DBusActivatable=true`, which requires the app to be activatable at the
well-known name equal to the `.desktop` basename, so the package also ships a D-Bus service file
for that name (main design section 9 lists one under `share/`).

Choose the app id once. It must equal the `.desktop` basename, the D-Bus name and the portal app id.
Changing it later resets every portal grant.

### Parent watch

Replace the executable-name test in `service/parent_watch.py` (`APP_EXECUTABLES`). Today the
decision calls `local_peer.process_path`, which loads `libproc.dylib`; on Linux that call raises,
and `decide` turns a parent it cannot read into `OFF`, so the watch would silently never start.
The shell passes its pid, start time and boot id in the frame's `parent` field. The service
compares them with `getppid()` and `/proc/<pid>/stat`, and treats any difference as "the app is
gone". The watch also needs `HARBOR_LAUNCH_NONCE` in the environment (see above). Three layers:

1. The service sets `prctl(PR_SET_PDEATHSIG, SIGTERM)` on itself at start-up, then re-checks
   `getppid()` against the recorded pid to close the race with a parent that died first. The signal
   is tied to the thread that created the process, so the shell spawns the service from a thread that
   lives as long as the shell.
2. The existing one-second `getppid()` poll, comparing against the recorded pid and start time. A
   subreaper (`systemd --user`) means the new parent after a death is not necessarily pid 1; test
   `!= recorded`, as the code does now.

The shell owns the service as its child. There is no systemd unit in v1 (headless mode is later,
and would add `KillMode=control-group` then).

### Reset caller proof

In the `/resetharbor` handler (`service/harbor_reset.py`), read `SO_PEERCRED` from the transport
socket and require pid, start time and boot id to match the launch receipt. The shell itself, not a
helper it forks, must make the request. Two things in today's code stop this working as written.
`require_app_caller` refuses any request whose ASGI `client` and `server` are not `127.0.0.1`
TCP addresses, and over a Unix socket both are `None`, so that test is replaced, not extended.
And the handler has no way to reach the socket's credentials (see "Not yet proven"). Delete the
`libproc` structure parsing in `service/inference/local_peer.py` and `harbor_reset.py` (the
136-byte `proc_bsdinfo` and 792-byte `socket_fdinfo` layouts).

### Secret store

One module, `service/platform/linux/secrets.py`, behind the seams that already exist
(`google_tokens.LAUNCH` and `_real_launch`, `keychain_legacy.LAUNCH`, the one subprocess call in
`provider_credentials.resolve_keychain`).

**Backend 1: Secret Service** through SecretStorage 3.5.0 (pure Python; needs Python 3.10 or later,
`jeepney` and the compiled `cryptography` wheel), bundled in the service environment. Its package page names GNOME
Keyring, KWallet (since 5.97; KDE's `ksecretd` now serves the Secret Service interface) and
KeePassXC. oo7 is another Secret Service provider and Fedora 45 plans to make it the default;
SecretStorage against it is untested (see "Not yet proven").

- Item attributes: `xdg:schema=app.harbor.Credential`, `application=harbor`, `service=<service>`,
  `account=<account>`. Label `Harbor: <provider>`.
- Services and accounts, unchanged from the Mac:
  - `com.harbor.inference`, account `<name>:<sha256(normalised base URL)>`. The origin binding is
    kept.
  - `com.harbor.study`, account `openrouter` or `gemini`, plus the spare account
    `<provider>.pending` (`harbor_reset.legacy_key_accounts`).
  - `com.harbor.google`, account `google:<sha256(lowercased email)>`.
  - `com.harbor.assistant.vault`, account `vault-key-v1`.
- Write: `collection.create_item(label, attrs, secret, replace=True)`. Read:
  `next(collection.search_items(attrs)).get_secret()`. Use the `default` alias collection.
- Detect by name ownership or activatable names of `org.freedesktop.secrets` on the session bus.
  Never import a GUI toolkit to find out.
- Every call runs in a worker thread, never on the asyncio loop, with a 60-second ceiling for an
  unlock prompt. The existing serialisation lock, timeouts and failure-hold logic are reused.
  Secrets cross D-Bus (with the DH session algorithm) or stdin, never argv.
- "Not found" means "sign in again", never an error loop. A user who wipes their login keyring loses
  tokens; the service must say so once and ask.
- Do not use the `keyring` package (it picks a backend implicitly and can select an insecure one;
  it has no attribute search for the origin-bound account). `secret-tool` is a diagnostic only.

**Backend 2: encrypted file** (`service/linux/secrets.py`). Offered only on proof that there is no
keyring: no session bus, or a bus that says nobody provides one or can be started to. A keyring that
is locked, silent or failing to start is "unavailable", and the file is not offered for it.

- Path `$XDG_DATA_HOME/harbor/secrets.v1`, mode 0600, in a folder only the person can open. One
  AES-256-GCM box holds every item, so the file shows neither the names nor how many there are.
- The box's key is random. It is wrapped, also with AES-256-GCM, by a key that scrypt (n 2^17, r 8,
  p 1) makes from a passphrase the person types. Both are bound to the header. A file that names other
  scrypt settings is refused. The vault's key plays no part.
- The person types the passphrase into Harbor, which sends it to `POST /linux/secrets/file` (first
  time) or `POST /linux/secrets/unlock`. It is never stored. The service holds the box's key in memory
  until it stops or is told to lock.
- The person can change the passphrase: `POST /linux/secrets/passphrase` with `old` and `new`. Only
  the card may call it (`harbor_reset.caller_is_shell`), and the old passphrase is needed even while
  the file is open, so a window left open can't lock the person out. Every item is kept, under a new
  random box key and a new salt, so neither the old passphrase nor a box key learned before opens the
  new file. The file is replaced in one atomic write under its lock and read back before the answer
  says so; a write that fails leaves the old file and passphrase as they were. Anything that fails
  after the file was replaced (the folder's sync, the read-back) says to unlock with the new
  passphrase, never that nothing changed. Another process that had the file open must unlock it
  again. The card is to ask for the current passphrase and the new one twice, and to say that a
  forgotten passphrase can't be recovered.
- A new passphrase doesn't protect a copy of the file taken before the change: a backup, a
  snapshot, or the old file's blocks, which are not overwritten. That copy still opens with the old
  passphrase.
- After a wrong passphrase, at unlocking or changing it, the service waits before it answers:
  0.5 s, then twice as long each time, up to 4 s, until a right one. The wait holds no lock, and
  it is per caller rather than a limit on guessing: callers that ask at the same time each wait
  their own turn, and only one change derives its keys at a time. The real control is that only
  Harbor's own window may call the routes; a copy of the file is guarded only by scrypt.
- While the file exists it is the only store. Harbor never falls back to a plain file, and
  `GET /linux/secrets` says which store is in use.
- An empty file, `keyring-used`, marks that Harbor has saved something in a keyring here. If that
  keyring is gone, the person is told what the file would hide, and that the old values stay in the
  keyring and would be used again if the file were deleted. `DELETE /linux/secrets/keyring` removes
  an old item only when the file opens and holds one of the same name; any other is kept, so the
  only copy of something is never deleted. It needs `agreed: true`, which Harbor's window sends after
  asking. Only the card may call it (`harbor_reset.caller_is_shell`); a build that can't tell refuses everybody.
- Before it sends `agreed: true`, the card shows, in words, without values:
  - what goes: the older copies in the keyring of passwords and keys Harbor's encrypted file also
    holds, which the file's copies replace;
  - what stays: anything the file doesn't hold, because that copy is the only one, and every entry
    of other apps;
  - that the keyring's dialog may ask to be unlocked, and that saying no there removes nothing;
  - buttons "Remove older copies" and "Not now". Only the first sends `agreed: true`.
  Afterwards it shows the answer's `kept` sentence when something stayed. If the removal stops part
  way, the answer says that nothing needed is gone and that trying again is fine; it never asks the
  person to delete entries by hand. The status is announced again either way, and the log names the
  step it stopped at and the error's type, never a name or value.
- If the mark is there and an open keyring holds nothing of Harbor's, the person is told their
  passwords are gone, not that none were ever saved.

**Accepted gaps.** The first four are limits of the design:

1. Any program running as the person can read any item in a Linux keyring. Harbor's own commands are
   kept off the session bus by the sandbox.
2. Where no keyring runs, a program of the same person can claim the keyring's name on the session
   bus and be handed what Harbor saves. Harbor cannot tell it from a real one.
3. The check on commands reads the names in them. A name that a command builds as it runs is not
   worked out. The sandbox is what stops those.
4. Putting back a whole older `secrets.v1` is not detected: each copy is sound by itself.

The other four were accepted when this store was added, to be closed later. Two are closed:

5. The passphrase can't be changed yet.
6. Closed: Reset Harbor calls `capabilities.forget()`, and this part's `forget()` runs `erase_all()`,
   which clears both stores.
7. A `gmail.json` copied from a Mac that still holds a token is not moved at start-up. Its token
   goes into the password store at the next Google sign-in or disconnect (`gmail_source._move_plain`),
   and Reset Harbor ends it at Google; until then it stays in the 0600 file.
8. Closed: a wildcard in a command is worked out wherever `XDG_DATA_HOME` points
   (`policy._linux_glob_reaches_passwords`).

What the user is told, in setup and on the permissions page: the Linux keyring has no per-program
access rule and no prompt per read. Any program running as the user can ask for any item. That is
the same boundary `SECURITY.md` already states for `security` on the Mac, but it is weaker than the
Mac's pinned-binary lists for engine keys, and Harbor says so.

`provider_credentials._reuse_enabled()` stops using `platform.machine() == "x86_64"`. It becomes an
explicit per-platform setting, off on Linux (there is no password-dialog latency to hide).
`keychain_legacy` is off (`HARBOR_KEYCHAIN_LEGACY=off`). `HARBOR_GOOGLE_KEYCHAIN=off` keeps its
meaning in tests: refuse real stores. Note that `provider_credentials.resolve_keychain` calls
`subprocess.run` directly and does not go through a `LAUNCH` seam, and it accepts only printable
ASCII values of at most 4096 characters; the Linux store returns values under the same rule.

**Study isolation.** On the Mac the Study key is trusted only to Harbor and `security`. On Linux
"separate from other cloud features" is a naming separation only. The Study page and docs say so.

### Engine key and credential generation

Mac-mini and local-oMLX keys are dropped. If Harbor spawns `llama-server`, the key is generated per
launch. A key in argv (`--api-key`) is readable by
every user on the machine through `/proc/<pid>/cmdline` unless `/proc` is mounted with `hidepid`.
llama.cpp's server also takes `--api-key-file FNAME` (one key per line) and the `LLAMA_API_KEY`
environment variable (both are in its server README), so the key is passed with `--api-key-file`,
never on the command line: mode 0600 in
`$XDG_RUNTIME_DIR/harbor/engine/`, written by the service before it spawns the engine. Keep
`~/.moe/.credential-generation`, `.helper-transaction.json`, `.provisioning.lock` and
`service/config/quarantine.py` as they are; they are plain POSIX `flock`, `lstat`, uid and mode
checks. The key adds nothing against other processes of the same user, because the engine socket
directory is 0700 and the same user can read the keyring anyway. What stops other users is the 0700
socket directory, not the key. The key keeps the wire format the same as the Mac.

`quarantine.py` reads `Path.home()/.moe` even when `HARBOR_HOME` is set, on purpose. That is wrong
inside Flatpak or a rootless container whose home differs from the host's. Flatpak is a later
flavour (main design section 9), so this is a note for that work, not a v1 change.

### Browser bridge

Follows the main design: the extension connects to `127.0.0.1` on a loopback port of its own (not
the service's 8765), with the existing HMAC-sealed frames and a pairing code shown in the card. The
listener stays off until the user pairs. Native messaging is a later optional tier.

- Per-activation keys stay in memory and in a 0600 file under `$XDG_RUNTIME_DIR/harbor/bridge/`
  (tmpfs, gone at logout). The Keychain storage is not needed. Keep `BrowserBridgeKeyring` and its
  rotate, revoke and sweep lifecycle as ported logic behind the same `BrowserBridgeCredentialStore`
  protocol.
- The enabled-profile list moves from `UserDefaults` to `$XDG_CONFIG_HOME/harbor/settings.json`.
- `service/browser/host.py` has hard-coded Darwin constants (`_SOL_LOCAL=0`, `_LOCAL_PEERCRED=1`,
  `_LOCAL_PEERPID=2`, a 76-byte `xucred`). They are wrong on Linux and fail only at call time. On
  Linux the peer check is `SO_PEERCRED` wherever a Unix socket is used (a later native-messaging
  relay tier, if it is built), and the pairing code plus HMAC on the loopback port.
- The module's whole shape is Mac-specific: the app listens, the backend is the client of the
  app's control socket, and `host.py` "never listens". With the extension talking straight to the
  service on loopback, a listener has to be written in the service; the browser subsystem file owns
  that. This file only requires that it checks the pairing key before anything else.
- The limit: nothing proves which program is on the other end of the loopback port except the
  pairing key. On the Mac the bridge checks a code signature. A page cannot reach the port because
  the guard requires the key and the Host and Origin rules.

### Vault

gocryptfs 2.x (FUSE, AES-256-GCM, no root) mounted on `~/.moe` with `fusermount3`. Off by default.

Layout:

```
$XDG_DATA_HOME/harbor/vault/cipher/     gocryptfs ciphertext directory
$XDG_DATA_HOME/harbor/vault/vault.json  state file (must stay outside ~/.moe)
~/.moe/.harbor-vault                    marker, written after the first successful mount
```

The Swift `HarborVault.Layout` and Python `service/vault.py` `support_dir()` both hard-code
`~/Library/Application Support/Harbor`; the Linux port adds a platform branch to the Python side.
The engine directory stays outside the vault, as today, and `HARBOR_HOME` is never vaulted.

Commands, with the key never in argv:

| Step | Command |
|---|---|
| Create | `gocryptfs -init -q <cipher>` with the key as the password, read from a private file descriptor with `-passfile` or from an `-extpass` helper. The recovery key is the master key, shown in the card as 64 hex digits in the existing 16-by-4 layout. Do not count on `-init` printing it: the current `init_dir.go` prints no master key, and `-q` turns all informational output off. Read it afterwards with `gocryptfs-xray -dumpmasterkey <cipher>/gocryptfs.conf` (documented in the xray man page; it asks for the password), or generate it in Harbor and pass it to `-init -masterkey=stdin`. Which one is used is not decided; see "Not yet proven". |
| Mount | `gocryptfs -q <cipher> ~/.moe` with the password through `-passfile` or `-extpass` |
| Unmount at quit | `fusermount3 -u ~/.moe` (never forced) |
| Stale mount at launch | If `stat(~/.moe)` fails with `ENOTCONN`, run `fusermount3 -uz ~/.moe` first |
| Recovery | `-masterkey=stdin` with the recovery key |

Key: 256 random bits as 64 hex in the Secret Service item `com.harbor.assistant.vault` /
`vault-key-v1`. With no provider, the gocryptfs password is a passphrase typed in the card at each
login and never stored; gocryptfs does the scrypt hashing.

Turn-on flow, kept from the Mac and recorded step by step in `vault.json`:

1. Settings writes `enable-requested`. The shell quits and reopens (the vault must be up before the
   service reads `~/.moe`).
2. Record `start`; make or reuse the key; initialise the cipher directory.
3. Move the engine directory out of `~/.moe` if it is inside.
4. Rename `~/.moe` to `~/.moe-vault-migrating`; mount on a fresh empty `~/.moe`. gocryptfs refuses
   to mount over a non-empty directory (exit code 10), so the order matters.
5. Copy with `rsync -aH --numeric-ids` (or a Python copy); `fsync` replaces `F_FULLFSYNC`. Add an
   indexer opt-out where one is known. Do not add `-A` or `-X` until tested: gocryptfs documents
   ACLs only behind its `-acl` option, and its extended-attribute support is not described in the
   current man page.
6. Verify every directory, link and file by SHA-256. Write `.harbor-vault`. Record `active` with
   `erase_pending`.
7. Delete the plain copy. Say plainly that snapshots (btrfs, ZFS, LVM), file-system journals, SSD
   wear levelling and backup tools may keep the plain data. Secure erase is not promised.

Rollback on failure and at the next launch is the existing state machine. The service still exits
with 76 while an active vault is not mounted. The service's own check (`vault.is_unlocked`)
already uses `os.path.ismount` plus the marker file, so it needs no change; only the Swift
`statfs` test goes. The shell side may add `/proc/self/mountinfo` to tell a gocryptfs mount from
another one.

Where systemd exists, the mount may run in a transient `systemd-run --user` unit so a session end
unmounts it. That needs gocryptfs in the foreground (`-fg`; by default it forks away and the unit
would see it exit) and an unmount on stop. Neither has been tried (see "Not yet proven").
Elsewhere, the shell unmounts at quit and cleans up at next launch.

What the user is told: gocryptfs hides file contents and names but shows the number of files, their
sizes and the directory shape. The key is only as strong as the login that unlocks the keyring.
There is no turn-off flow on Linux yet; the Mac has one (`docs/vault.md`).

Package names: `gocryptfs` and `fuse3` on every family. Also ship the upstream static `gocryptfs`
binary as a fallback. Not available: Flatpak (the sandbox cannot mount), containers without
`/dev/fuse`, systems without `fuse3`. In those the vault row reads "not available here" with the
reason and recommends disk or home-directory encryption. If the home is already under
`systemd-homed`, the row says "your home is already encrypted".

### Permissions page

"What Harbor can reach" replaces the TCC list. The GTK shell cannot run the Swift
`NotchPermissionPage`; it ports that file's pure row logic (its `Item` and `State` cases
`checking`, `notAsked`, `allowed`, `notAllowed`, `notOnThisMac`, and its action and wording
functions) with a new item list and three extra states (`needsSetup`, `unavailableOnThisDesktop`,
`sandboxed`). Microphone is not a row in the Mac page today (it is asked at first voice use); it
is a new row here.

- **Tier A, reach.** One row: "Harbor can read what your account can read." No permission exists on
  Linux for files, microphone or the keyring, and the page says so instead of showing fake
  "Allow" buttons.
- **Tier B, asked when used.** Screen capture, global shortcut, autostart. Shown as "asked on first
  use" where the backend asks, and "not asked on this desktop" where it does not (older KDE
  Plasma takes a screenshot with no dialog). A portal dialog appears only after the user clicks the
  row's button. Harbor never asks on its own.
- **Tier C, detected.** Secret store, notification server, calendar or contact source, microphone
  source, AT-SPI, sandbox. Shown as detected, not detected, or needs setup, with the install line
  for this distro.

Probes: `XDG_SESSION_TYPE` and `XDG_CURRENT_DESKTOP`; properties on
`org.freedesktop.portal.Desktop` (for example Screenshot `version` and `AvailableTargets`);
name ownership of `org.freedesktop.secrets` and `org.freedesktop.Notifications`; `org.a11y.Bus`;
the PipeWire default source. In Flatpak, parse `/.flatpak-info` to list the sandbox's static grants.

Portals need to know the app. A host (non-Flatpak) app resolves its id from a `.desktop` file launch
or a systemd `app-<id>-*.scope`, or must call `org.freedesktop.host.portal.Registry.Register(app_id)`
before any other portal call on that D-Bus connection; the Registry page says it can be called
once and errors if called after another portal method. From xdg-desktop-portal 1.21, GlobalShortcuts
and Background autostart require a valid app id (its release notes, items 1817 and 1793). That Inhibit
also fails without one is from a blog post only. Ship `<appid>.desktop`, and call `Register` when
the shell is started from a terminal.

Rows for the removed Mac items: Calendar and Reminders become "Connect a calendar" (Google, CalDAV,
local `.ics`); Contacts becomes "Connect contacts"; Mail becomes "Connect mail". "Allowed" means "a
source is configured and reachable". The `contactsWait` flag goes away because it depended on Full
Disk Access for Messages.

### Portal-gated capabilities

- **Screen capture.** `org.freedesktop.portal.Screenshot` (version 3). Call
  `Screenshot(parent_window, {modal: true, interactive: false, target: <one value>})`. Read the
  `AvailableTargets` property first: it is a bitmask (1 screen, 2 window, 4 area, 8 active
  window), but `target` takes one of those values, not a combination. The result is a file URI in
  the `Request::Response` signal. Whether the user is asked each time depends on the backend: the
  portal frontend can store a `screenshot` permission, and the KDE backend added a first-use
  dialog that saves the answer (KDE bug 495781, fixed in 6.4.0), so older Plasma releases take a
  non-interactive screenshot with no prompt at all. Optional: `ScreenCast` with
  `persist_mode=2` and a stored `restore_token` (single use; save the new token after each call),
  `OpenPipeWireRemote`, grab one frame, close. X11 captures directly. On wlroots,
  `xdg-desktop-portal-wlr` implements Screenshot and ScreenCast; without a portal backend, `grim`.
  The row says "asked each time", "asked once" or "not asked" according to what the backend did.
- **Global shortcut.** `org.freedesktop.portal.GlobalShortcuts`: `CreateSession`, then
  `BindShortcuts([('toggle', {description, preferred_trigger})])`, listen for `Activated`;
  `ConfigureShortcuts` (version 2) opens the portal's own dialog. Probe with a timeout, because some
  backends accept `CreateSession` and never answer `BindShortcuts`. Fallbacks, in order: `XGrabKey`
  on X11; a compositor binding that runs `harbor ctl ask`. The tray click and `harbor ctl` always
  work. The surface subsystem owns the full ladder.
- **Notifications.** Check name ownership of `org.freedesktop.Notifications` and call
  `GetCapabilities`; use actions only if `actions` is reported, else show the action in the card.
  In Flatpak use `org.freedesktop.portal.Notification` (`AddNotification`, `ActionInvoked`,
  `display-hint` of `tray` or `persistent` for reminders). Linux has no "denied" state; a muted app
  cannot be detected. Do Not Disturb is handled by the activity subsystem.
- **Microphone.** No portal exists. Detect a PipeWire or PulseAudio source, record only after the
  user's press, and show Harbor's own recording indicator (icon state plus a level meter in the
  card), because the desktop may show none.
- **Reading windows.** Read-only AT-SPI. Get the address from `org.a11y.Bus.GetAddress` on the
  session bus and walk the tree with Atspi (`python3-gi` with the AT-SPI typelib). Chromium,
  Electron and Qt applications may publish nothing until accessibility is switched on. The row says
  "Reading windows works" or "Turn on accessibility", and search says when it could not read a
  window. Synthetic input needs the RemoteDesktop portal (libei) with a consent dialog; it is not in
  v1, and tool descriptions that promise "click this for you" are hidden on Wayland.

### Reset Harbor

Keep `service/harbor_reset.py` (the keep list, marker, trash retry, vault interplay). Replace the
shell side, in this order:

1. Unmount the vault if mounted.
2. Call the service reset.
3. Delete Secret Service items where `application=harbor` for `com.harbor.inference`,
   `com.harbor.study` and `com.harbor.google`; delete `secrets.v1`. The vault key goes only on an
   explicit second choice, because without it and the recovery key the data cannot be read.
4. Remove `$XDG_CONFIG_HOME/harbor`, `$XDG_CACHE_HOME/harbor`, `$XDG_STATE_HOME/harbor` and
   `~/.config/autostart/<appid>.desktop`.
5. Reset portal grants (see "Not yet proven").
6. Relaunch by spawning the shell again and exiting.

Reset still leaves the engine key and the provisioning folder alone.

### Shell and skill sandbox

Main design section 8 is the authority. `harbor-jail` has two forms. Form A is bubblewrap, where
unprivileged user namespaces work. Ubuntu 24.04 and later need an AppArmor profile for that, and no
package carries one (`SHIP_APPARMOR_PROFILE = False` until the profile has had its own review), so
there Form B is used. Form B is used wherever bubblewrap cannot start: Landlock
for files plus a seccomp filter, with `no_new_privs`. If neither works, skill tools and document
readers are refused and every shell command asks; there is never a silent unsandboxed fallback.
This section adds the rules for the two forms and for the policy tables.

- **Probe at start-up.** Form A, bubblewrap: run a trivial `bwrap --unshare-all ... true`. Form B, Landlock: call
  `landlock_create_ruleset(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION)`; `ENOSYS` means the kernel has
  none, `EOPNOTSUPP` means it is disabled at boot. Landlock needs `landlock` in the kernel's `lsm=`
  list. Detect at run time, never by distro name.
- **Bubblewrap form.** Read-only system tree; Harbor's own data, the keyring socket and the install
  tree hidden or read-only; a tmpfs over `~/.moe` so the tool cannot see it; writes only where the
  grant says.
- **Form B (Landlock plus seccomp).** New and unproven (Not yet proven; its exit test is in M6).
  Rules are additive, so "home minus `~/.moe`" cannot be written. The Landlock
  profile is an allowlist: read on the system tree and the working folder, write only on the
  working folder, `$TMPDIR` and folders the user allowed. The helper sets `no_new_privs`, handles
  every filesystem right the kernel's ABI knows, applies the rules, then `execve`s. A sandboxed
  thread cannot `mount` or `pivot_root`, which also blocks mounting over `~/.moe`. ABI 4 adds TCP
  bind and connect port rules. They are an allowlist by port number with no address field, so they
  cannot say "deny 127.0.0.1:8765"; to block that one port the profile would have to allow all
  the others, to any host. Treat the API port as reachable from a Form B tool; the
  app key is the defence. Landlock does not cover Unix sockets before ABI 9, so Form B relies on
  the seccomp filter: it refuses creating or connecting `AF_UNIX` sockets, and any other socket
  family the profile does not allow. That filter is what keeps a tool off the session bus, the
  keyring socket and Harbor's own sockets (the backend socket and the engine socket).
- **Neither works.** Commands, skill tools and document readers are refused and say why. Full
  access is offered only after a probe passes (main design section 8).
- **How a command is handed over.** In an open file with no name, never on a command line:
  `systemd-run` expands `$` in its command line from v258, and any version writes that line to the
  journal. The helper writes "started" to a second such file just before the command begins, and
  seals it. "Nothing was run" is said only without that word, never from an exit code or a text.
- **Known limits of what is built.**
  - A startup file that isn't there can't be made read-only. One that appears while a command runs
    is moved aside when the command ends, whoever made it, and the person is told. Until then
    something that starts in that moment could read it. The same goes for a link on the way to a
    startup file or to Harbor's data, which is pointed back.
  - Data and keyring folders are never moved. Harbor makes its own before a command, so they are
    hidden. A keyring folder that appears while a command runs can be seen by that one command.
  - Landlock has no rule for modes and times. Where this form is used, a command can
    `chmod` files in Harbor's folder while it runs. Harbor puts the modes back when it ends. In an
    archive install the same holds for Harbor's program files, and there they are not put back:
    the person installs Harbor again.
  - Landlock can't hide that a file exists: names can be found by trying them.
  - Neither form can tell this computer from the internet. A command can reach every local port
    but Harbor's and the engine's. A skill's tool can reach ports 53, 80 and 443, and send UDP, on
    this computer too. The Mac refuses a skill all of this computer. The card for a new tool says so.
- **Making new tools is off.** `create_tool` names folders in lists, and `~/Downloads` in a list is
  not yet turned into the person's own folder before the card is shown (`service/linux/dirs.py`).
- **Resource limits.** A transient `systemd --user` scope (`systemd-run --user --scope`) sets
  memory, task and CPU limits. I/O limits are not set by default.
- **Policy tables** (`service/safety/policy.py`, `config/policy.yaml`): already present and
  needing no Linux work: `~/.ssh`, `~/.gnupg`, `.bashrc`, `.profile`, `.zshrc` and the other shell
  start-up files, `.local/bin`, `/etc`, `/usr`, `/bin`, `/sbin`, and the commands `sudo`, `doas`,
  `su`, `pkexec`, `mkfs`, `fdisk`, `crontab`, `shutdown`, `reboot`. Add to the protected paths
  `~/.local/share/keyrings`, `~/.local/share/kwalletd`, `~/.config/autostart`,
  `~/.config/systemd/user`, `~/.config/environment.d`. Add to the dangerous commands
  `secret-tool`, `busctl`, `gdbus`, `dbus-send`, `systemctl --user`, `systemd-run`, `at`,
  `gsettings`, `dconf`, `kwriteconfig*`, `flatpak-spawn`, `cryptsetup` and the Linux package
  managers, in addition to the main design's list.

### Engine process trust

oMLX attestation (`service/inference/local_peer.py`, `attributed_transport.py`, `bundled_peer.py`)
is replaced for Harbor's own engine by construction: the service starts `llama-server` as a direct
child on a Unix socket in `$XDG_RUNTIME_DIR/harbor/engine/`. Before it sends a credential or a
prompt it checks the recorded pid, start time and boot id, that `getppid()` of the engine is the
service, that the process is the only holder of the socket, and `readlink /proc/<pid>/exe`.

Trust in the binary is the file system's: the install tree is owned by root (native packages) and
checked against a hash manifest shipped in the signed package; `rpm -V` or `dpkg --verify` can be
an extra check. In the per-user archive install the tree belongs to the user, so any process of that
user can replace it, and the card says so. The Mach-O check becomes an ELF magic check. An engine
that Harbor did not start (for example a system Ollama) is connect-only, needs a user pin of path
and SHA-256 in `~/.moe/engine-authorization.json` (replacing `omlx-runtime-authorization.json`),
and shows "engine not attested", which is the existing degraded mode.

### Launch at login

Native packages: write or remove `~/.config/autostart/<appid>.desktop` (`Exec=harbor --background`).
Flatpak (later): `org.freedesktop.portal.Background.RequestBackground(parent_window, {reason,
autostart: true, commandline: ['harbor', '--background'], dbus-activatable: false})`; the portal
rejects this without an app id. Sway, Hyprland and niri do not run XDG autostart unless configured,
so the row shows the line to add. At login the keyring can still be locked; the service waits or
shows a prompt and never fails silently.

### State on disk

`~/.moe` stays the data root. Everything else moves, matching the main design:

| What | Where |
|---|---|
| Sockets, app lock, per-launch tokens, bridge keys | `$XDG_RUNTIME_DIR/harbor` (0700) |
| Backend log, battery history | `$XDG_STATE_HOME/harbor` (`backend.log` replaces `$TMPDIR/moe-backend.log`) |
| Caches | `$XDG_CACHE_HOME/harbor` |
| Shell preferences that lived in `UserDefaults` | `$XDG_CONFIG_HOME/harbor/shell.json`, no secrets |
| Vault state, `secrets.v1`, engine files | `$XDG_DATA_HOME/harbor` |

Defaults are `~/.local/share`, `~/.config`, `~/.local/state`, `~/.cache`. Socket paths must fit in
`sun_path` (108 bytes), so a long runtime-dir path is a start-up check.

If `XDG_RUNTIME_DIR` is unset (some `su` and non-systemd sessions), the shell does not use `/tmp`.
It creates `$XDG_STATE_HOME/harbor/run` with mode 0700, checks uid and mode with `lstat`, refuses if
they are wrong, removes it on exit, and `harbor doctor` reports it. An earlier proposal was
`/tmp/harbor-<uid>`, which the main design rules out.

### Release signing

Main design section 8 is the authority: SHA-256 sums in the release body, one OpenPGP key that signs
the apt and rpm repositories and the tarball, build provenance from CI. Details:

- **apt.** Binary key file, a deb822 `.sources` file with `Signed-By` pointing at it, key shipped in
  a `harbor-archive-keyring` package under `/usr/share/keyrings`. No `apt-key`, nothing in
  `trusted.gpg.d`; pin priority 100 or lower.
- **rpm.** Sign the packages and the repository metadata; `.repo` file with `gpgcheck=1` and
  `repo_gpgcheck=1`; key in the repo and a keyring RPM. zypper uses the same signed RPMs.
- **Arch.** PKGBUILD with checksums against a signed source tarball.
- **Other distros.** Tarball plus a detached OpenPGP signature and `SHA256SUMS`.
- **Key handling.** Offline master key, a signing subkey, a written rotation plan. The release key is
  a single point of compromise.
- ML-DSA is not used. No distro package manager can verify it.
- Flatpak (later) has its own repository signing (`flatpak build-update-repo --gpg-sign`); its
  `finish-args` become the declared permissions that the permissions page reads back.

## By desktop

State of each feature, assuming a native package.

| | GNOME Wayland | KDE Plasma Wayland | COSMIC | wlroots (Sway, Hyprland, niri, labwc) | X11 (Xfce, Cinnamon, MATE, i3) |
|---|---|---|---|---|---|
| Credential pipe, app key, Unix-socket trust gate, parent watch | works | works | works | works | works |
| Secret Service store | works (gnome-keyring or oo7) | works (`ksecretd`) | limit: no first-party keyring seen; file store unless gnome-keyring or KeePassXC installed | limit: only if the user runs a provider (PAM-unlocked gnome-keyring is common); else file store with passphrase | works (gnome-keyring is usual) |
| Encrypted-file secret fallback | works | works | works | works | works |
| Vault (gocryptfs) | works with `fuse3` | works | works | works | works |
| Vault inside Flatpak | not available | not available | not available | not available | not available |
| Screenshot portal | works; asks, and may remember the answer (unverified) | works; first-use dialog from Plasma 6.4 | works (own portal; unverified) | limit: needs `xdg-desktop-portal-wlr` or Hyprland's portal, else `grim` | works, no permission |
| GlobalShortcuts portal | limit: GNOME 48 and later (GNOME 46 and 47: extension key or a Custom Shortcut running `harbor ctl ask`); sources conflict | works | not confirmed; compositor binding | Hyprland works; sway uses a compositor binding; niri uses the portal only on builds that include it, else a config binding | `XGrabKey` |
| Notifications | works | works | works | limit: needs mako, dunst or swaync | works |
| Microphone | works | works | works | works | works |
| AT-SPI window reading | works | works | works | works | works |
| Synthetic input | not offered | not offered | not offered | not offered | later (XTest, opt-in) |
| Calendar and contacts through CalDAV, CardDAV, Google | works | works | works | works | works |
| Autostart | works | works | works (unverified) | config line | works |
| `harbor-jail` (Form A bubblewrap, Form B Landlock plus seccomp) | kernel and AppArmor dependent | same | same | same | same |
| Browser bridge, deb or rpm browsers | works | works | works | works | works |
| Browser bridge, Snap or Flatpak browsers | works (loopback port, no native host) | works | works | works | works |

### By distro

- **Debian, Ubuntu, Mint, Pop!_OS:** `gocryptfs`, `fuse3`, `gnome-keyring` (present in default
  desktop installs), `python3-gi`, `gir1.2-atspi-2.0`, `libsecret-tools` (diagnostic only),
  `bubblewrap`. Ubuntu 24.04 and later turn on the AppArmor restriction on unprivileged user
  namespaces (23.10 added the `kernel.apparmor_restrict_unprivileged_userns` sysctl but left it
  off), so bubblewrap fails its probe unless an AppArmor profile allows it. No package carries one
  (`SHIP_APPARMOR_PROFILE = False`), so Form B is used there, from the `.deb` and the per-user
  archive alike.
- **Fedora:** the same names without `gir1.2-`; `python3-gobject`, `at-spi2-core`. Fedora 45 has an
  accepted change to switch the default Secret Service provider to oo7; a report says gnome-keyring
  still owned the bus name on a beta. Test both. SELinux in enforcing mode can deny memory
  protections to JIT-style runtimes; test the service under it.
- **RHEL, Alma, Rocky 10:** `gocryptfs` is in EPEL (2.5.4 on EPEL 9 and 10; 8 not listed). RHEL 8
  is not a supported target; from memory it has no Landlock, and whether it has `pidfd_open` is
  unchecked. RHEL 9's Landlock level is unconfirmed.
- **Arch, Manjaro:** `gocryptfs`, `fuse3`; a keyring provider is user-installed. `lsof` is not
  installed by default, which is why it is not used.
- **openSUSE:** gocryptfs is packaged on Tumbleweed (2.6.1) and Leap 15.6 (2.4.0). Repology does not
  list Leap 16, but SUSE Package Hub 16.0 lists 2.5.4, so Leap 16 should have it; check on a
  machine. gnome-keyring or KWallet by desktop.
- **Old LTS (Ubuntu 22.04, Debian 12, RHEL 9):** service, CLI and cloud mode only in v1; no card. A
  Flatpak edition comes after v1 and is a reduced one (main design section 1). Debian 12 has gocryptfs 2.3; Ubuntu 24.04 has 2.4.

## Dropped

| Feature | Why | What the user gets instead |
|---|---|---|
| Keychain ACL layer for engine and Mac-mini keys | Linux cannot pin a secret to a program. Secret Service items are readable by any process of the same user. | Per-launch keys by pipe or fd, 0600 files, `dumpable=0`, and a plain statement of the same-user boundary |
| Mac-mini keys; ML-DSA-65 and RSA publisher signing | Used only for Mac-mini offline runtime statements, not for updates or runtime trust. The helper compiles Swift at run time, which Linux hosts lack. | Nothing in v1. If a Linux node ever reads these statements, verify with `pyca/cryptography` 48 or later (`MLDSA65PublicKey.verify` with context `harbor-mini-offline-runtime-v2`), not the `openssl` CLI |
| Full Disk Access probe, `AccessProbe`, `PrivacyRelaunch`, reopen prompt | No per-app disk privacy layer for native packages | The "reach" row says the account's files are reachable. In Flatpak, a "files Harbor can see" row from the sandbox's grants |
| Automation permission and its answer cache | Apple Events do not exist | "Connect mail" (Gmail API, Graph, IMAP). No Notes or Messages source from Apple |
| `tccutil` reset, stale-grant logic, relaunch after a grant | Portal grants are keyed by app id and need no relaunch | A stable app id; reset steps in "Reset Harbor" |
| `com.wisp.*` copy-forward, shared Google token adoption, the 60-second login-password wait | Rename-migration code with Mac prompt behaviour | Nothing |
| Safari bridge | Mac-only browser | Chromium family and Firefox |
| Apple signing, entitlements, hardened runtime, notarisation | Not applicable | OpenPGP-signed repositories, SHA-256 sums, CI provenance |
| `hdiutil`, `ditto`, `mdutil`, `statfs`, `F_FULLFSYNC` vault mechanics | Mac tools | gocryptfs, `rsync`, `fsync`, `os.path.ismount` |
| `libproc` readers, `lsof`, `ps`, `csops`, Mach-O check | Darwin structures that fail at call time, not at import | `/proc`, `SO_PEERCRED`, pidfd, ELF check |
| `sandbox-exec` profiles | Mac-only | `harbor-jail` |

## Changes to existing code

Every item here is wrong or unsafe on Linux today and would fail quietly. Main design section 10
lists the same ones that cross subsystems; this list is the security part.

| File | What happens today | Fix |
|---|---|---|
| `service/config/provider_credentials.py:43` | `platform.machine() == "x86_64"` turns on the 5-minute in-memory key cache on every Linux PC (it means "Intel Mac" there) | Explicit per-platform setting from `service/platform/info.py`, off on Linux |
| `service/config/google_tokens.py` (`_real_launch`, `_run`) | `/usr/bin/security` is missing, so refresh tokens and the client secret fall back to a plain `gmail.json` | Secret Service backend behind the `LAUNCH` seam; encrypted file, never plain; remove Harbor/Quayside adoption and the 60-second wait |
| `service/config/keychain_legacy.py`, `provider_credentials.resolve_keychain` | Spawn `security` | Secret store module; `HARBOR_KEYCHAIN_LEGACY=off` |
| `service/inference/local_peer.py`, `service/harbor_reset.py` | Parse Darwin `proc_bsdinfo` (136 bytes) and `socket_fdinfo` (792 bytes) through `/usr/lib/libproc.dylib` | `service/platform/linux/peers.py`: `SO_PEERCRED`, `/proc/<pid>/stat`, `boot_id`, pidfd |
| `service/browser/host.py:56, 358-360` | `SOL_LOCAL=0`, `LOCAL_PEERCRED=1`, `LOCAL_PEERPID=2` and a 76-byte `xucred` | `SO_PEERCRED` with `struct 'iII'`; the module is also a client of an app-owned socket, which has no Linux counterpart (see "Browser bridge") |
| `service/credential_pipe.py` | Accepts exactly `version, pid, uid, role, generation, credentials` (+ `app_key`); any other key refuses the frame | Frame version 2: require `parent` (pid, start time, boot id), with tests for present, absent and malformed |
| `service/harbor_reset.py` (`require_app_caller`) | Refuses unless `client` and `server` are `127.0.0.1` TCP addresses; both are `None` on a Unix socket | Replace with the `SO_PEERCRED` proof, with a way to get the socket's credentials into the handler |
| `service/parent_watch.py:30` | Accepts only a parent executable named `Harbor` or `HarborApp`; the exe lookup uses `libproc`, which raises on Linux, so the watch turns itself off | Compare pid, start time and boot id from the launch frame; the service sets `PR_SET_PDEATHSIG` itself, re-checks `getppid()`, keeps the one-second poll |
| `service/config/credentials.py`, `quarantine.py` | A `~/.moe` made with umask 0002 (mode 0775) is quarantined; `quarantine` reads `Path.home()/.moe` even under `HARBOR_HOME`; the frame's `generation` must equal `HARBOR_CREDENTIAL_GENERATION` | The shell makes `~/.moe` 0700 and sets the variable before the first start; the real-home rule is revisited for the Flatpak flavour |
| `service/vault.py` | `support_dir()` and the state path are `~/Library/Application Support/Harbor/Vault`; `safety/policy.py` `_credential_roots` takes the vault record's folder from `support_dir()` | Platform branch to `$XDG_DATA_HOME/harbor/vault`; the policy root follows it with no separate edit |
| `service/skills/sandbox.py`, `service/safety/shell_sandbox.py`, `service/documents.py` | No `sandbox-exec`, so tools and readers run unsandboxed | Fail closed; `harbor-jail` |
| `service/config/policy.yaml`, `service/safety/policy.py` | `full_access: true` default; protected paths and dangerous commands are macOS only | Linux profile (tables above); full access only after the sandbox probe passes |
| `service/inference/attributed_transport.py`, `bundled_peer.py` | Rely on `lsof`, `csops`, Team ID, Mach-O magic | Harbor-spawned-engine checks above; ELF magic |
| `BackendManager.swift:280` (log) and `BrowserBridge.swift:1142` (socket folder `harbor-browser-bridge`) | The Swift app writes `moe-backend.log` and the bridge sockets under the temporary directory. `service/paths.py` does not use `$TMPDIR`. `/tmp` is shared and symlink-raceable on Linux, unlike the Mac's per-user temp | The Linux shell and the service write to `$XDG_STATE_HOME/harbor` and `$XDG_RUNTIME_DIR/harbor`; required, not tidy-up. Check `service/` for other `tempfile` uses before release |
| `service/study/connector.py` | Reads the Study key with `security` | Secret store, service `com.harbor.study` |
| Tool descriptions and refusal text that say "Full Disk Access", "System Settings", "Keychain" | Wrong for Linux users and for the model | Platform wording layer (main design section 10); re-run the model bench |
| Swift-only app code (`BackendTrust.swift`, `BackendOwnership.swift`, `PortGuard.swift`, `HarborVault.swift`, `Permissions.swift`) | Not built on Linux | Pure decision functions ported to Python with shared test vectors; the kernel-facts readers are new |

The frame's existing fields and checks, `local_http.py`, `safety/grants.py`, `safety/audit.py`,
`publication_authority.py` and the vault state machine's logic need no change. `service/safety/*`
file helpers (`O_NOFOLLOW`, `fchmod`, `fsync`, `os.replace`) are POSIX, but they have never run on a
FUSE mount; see "Tests".

## Tests

Layers are those in main design section 12.

| Layer | What | Proves |
|---|---|---|
| 1. Shared logic vectors | `BackendTrust.decide`, `BackendOwnership.verdict`, `PortGuard.verdict`, `HarborVault` step machine and the permissions row states exported from Swift as JSON; Python ports must match. One `HRBRCP1` frame fixture, byte for byte. | The ports decide the same as the Mac code; a non-Swift writer produces a frame the service accepts |
| 2. Service suite on Linux | Classify in the manifest: `credential_pipe`, `local_http`, `quarantine`, `grants`, `audit`, `paths`, `vault` (state machine with an injected runner), `parent_watch` (run, with the new rule); `local_peer`, `browser/host` Darwin cases skip with reason or are replaced by Linux versions | No unclassified test; peer and parent checks run on Linux |
| 2. Linux peer tests | A real Unix socket in a temp 0700 dir: `SO_PEERCRED` returns this pid and uid; a connection from a child with a different pid is refused for `/resetharbor`; a receipt with a wrong boot id is refused | The trust gate and reset proof |
| 3. Fakes | `python-dbusmock` for `org.freedesktop.secrets`: create, search, replace, locked collection, no provider, provider that never answers (60-second ceiling, off the event loop). Same for the notification server and portals (Screenshot, GlobalShortcuts that never answers `BindShortcuts`, Background, Registry) | Secret store logic, fallback selection, timeouts, row states |
| 3. Secret store files | Encrypted file: round trip, wrong key, truncated file, mode 0600, no plain token on disk after a Google sign-in on a no-provider run | "No plain-text secret on disk" (M0 exit test) |
| 4. Shell under compositors | Permissions page rows render for each detected state under sway headless, weston headless and Xvfb | The page reflects real detection |
| 5. Distro matrix | In each distro container: `harbor doctor` reports keyring, sandbox probe, FUSE presence; install `gocryptfs` from the distro and check version against the pinned minimum | Package names and versions in "By distro" |
| 6. Vault spike (own CI job where `/dev/fuse` exists) | Run the real stores on a gocryptfs mount: SQLite WAL (`-shm`), `fsync`, `os.replace` over an existing file, `chmod`, `O_NOFOLLOW`, mount root uid and mode, a kill of the FUSE daemon followed by the launch-time `fusermount3 -uz` cleanup, a crash at each migration step followed by rollback | The vault is safe to turn on. The same checks run as a start-up self-test inside an active vault, and the service refuses to start with a clear message if one fails |
| 6. Sandbox | `harbor-jail` under both forms: write outside the grant fails; `~/.moe` is invisible or unwritable; under Form B a connect to the session bus, keyring and backend sockets fails (M6 exit test); no sandbox means refusal | Fail-closed behaviour |
| 7. Real hardware | GNOME, KDE and one wlroots machine: keyring unlock at login, portal dialogs, hotkey, screenshot, autostart, a locked keyring under autologin | The open list below |

A named manual check covers what no fake can: unlocking a real keyring (gnome-keyring, `ksecretd`,
KeePassXC, oo7) from the service and from a cold login.

## Not yet proven

Claims below rest on a search snippet, memory, or nothing checked. Anywhere else in this file that
depends on one of them should be read with this list in mind.

**Needs a real machine**

- SQLite WAL, `fsync` and atomic rename-over on a gocryptfs mount for every Harbor database, the
  audit log and `grants.json`. No source says they work; the gocryptfs manual is silent. The vault
  does not ship until the spike in "Tests" passes.
- That the gocryptfs mount root shows the user's uid and mode 0700, so `service/config/credentials.py`
  accepts it; and whether `-passfile /dev/stdin` works or an `-extpass` helper is needed, on each
  packaged version (2.3 through 2.7).
- SecretStorage's session handshake against oo7, gnome-keyring 4x, `ksecretd` and KeePassXC: unlock
  prompts, whether the `default` alias exists, and behaviour when the login keyring is locked under
  autologin on GNOME, KDE, Sway and niri. Whether gnome-keyring on a Fedora 45 oo7 install behaves
  the same for SecretStorage clients.
- Whether xdg-desktop-portal 1.21 and later accepts a host app for GlobalShortcuts, Background and
  Inhibit when launched from a `.desktop` file versus a terminal, and whether `Registry.Register`
  fixes the terminal case on each backend. Which GNOME releases answer `BindShortcuts` for host
  apps.
- `uvicorn.Config(fd=...)` and `Server.serve(sockets=[...])` are confirmed in uvicorn's `server.py` (`fd`
  wraps the descriptor as `AF_UNIX`; `sockets` takes any sockets), but nothing has been run.
  Not settled: that a protocol subclass passed as `http=` can read the connection's `SO_PEERCRED`
  and hand it to a request handler. uvicorn leaves
  `scope["client"]` as `None` for a Unix socket and exposes no socket to the app. Also open: what the
  Linux shell's `http.client` gives for a Unix socket. If the subclass fails, the app key alone gates
  the socket and `/resetharbor` needs another proof, such as a one-time token in the credential
  frame.
- Which kernel release added `SO_PEERPIDFD` (believed 6.5), and so which supported distros have it.
  RHEL 8, Ubuntu 22.04 and Debian 12 use the pid, start-time and boot-id receipt.
- Landlock: which ABI each supported distro's stock kernel gives, whether `landlock` is in the
  `lsm=` list there (RHEL 9 is "v1 at best" from memory), and whether Flatpak's seccomp filter
  allows the `landlock_*` calls. The ABI-to-kernel-version map beyond 5.13 is from memory.
- Form B of `harbor-jail` (Landlock plus a seccomp filter that refuses `AF_UNIX` sockets and other
  families the profile does not allow, with `no_new_privs`) is new and unproven: that a tool run
  under it cannot reach the session bus, the keyring socket or Harbor's sockets, and that normal
  tools still run. Its exit test is part of M6.
- AT-SPI: whether Chromium and Electron publish trees once `org.a11y.Status` `IsEnabled` is set,
  and what a host reader sees of Flatpak apps.
- Whether Tracker and Baloo skip the plaintext `~/.moe` mount.
- Whether `flatpak permission-reset <app-id>` or the PermissionStore API clears grants for a host
  app id, so "permissions revoked" can be promised in Reset Harbor.
- That the pinned llama-server build has `--api-key-file` and accepts a `.sock` path in `--host`.
  Both are in the current upstream server README; neither has been run on the pinned tag.
- What `PR_SET_DUMPABLE=0` does to the process's own `/proc/self` files. Most `/proc/<pid>` entries
  turn root-owned for a non-dumpable process, which may break opening `/proc/self/fd/N` (main
  design section 10 uses it for the attachment folder check). Test before the service sets the flag
  in release builds.
- That a child that execs (a skill tool, `llama-server`) is dumpable again, so the service can still
  read the engine's `/proc/<pid>/exe` for the engine process trust check.
- Whether `gocryptfs -init` prints the master key in any packaged version (2.3 to 2.7). The current
  source does not. Which of `gocryptfs-xray -dumpmasterkey` and `-init -masterkey=stdin` the vault
  uses, and how `gocryptfs-xray` reads its password with no terminal.
- Whether a gocryptfs run under a transient `systemd-run --user` unit unmounts cleanly on stop
  (`-fg`, SIGTERM handling, `ExecStop`), and whether `rsync -A` or `-X` works onto a gocryptfs mount.
- Whether the GNOME Screenshot backend asks once and remembers, or asks every time; the portal
  frontend can store a `screenshot` permission, and the GNOME backend's behaviour was not read.
- Whether an ML-DSA-65 signature from CryptoKit with context `harbor-mini-offline-runtime-v2`
  verifies in `cryptography` 48 or later, and the reverse. Only matters if a Linux node ever reads
  Mac-mini statements.
- The COSMIC notification, portal and tray behaviour; the COSMIC screen-capture portal.

**Search snippet only**

- `SO_PEERPIDFD` was added by a 2023 patch series (lore.kernel.org link below); the exact release
  is not confirmed.
- GlobalShortcuts support by desktop: KDE and Hyprland implement it; GNOME 48 and later is
  contested; one report says niri through the GNOME portal never answers `BindShortcuts`; sway and
  COSMIC unconfirmed.
- The Secret Service specification offers no per-binary access control (taken from a search
  result, not read in full).
- Flatpak cannot mount FUSE (a 2021 mailing-list thread).
- Ubuntu 23.10 added the AppArmor restriction on unprivileged user namespaces (off by default) and
  24.04 turned it on; a purpose-built bubblewrap profile is suggested for other programs that
  depend on it, and a profile once broke Flatpak.
- Ubuntu 26.04 and RHEL 10.1 ship OpenSSL 3.5 with ML-DSA; RPM 6 and OpenPGP v6 post-quantum
  signatures are technology preview on RHEL 10.1.

**From memory, unverified**

- That `PR_SET_DUMPABLE=0` hides `/proc/<pid>/mem` and `environ` from same-uid processes. The
  ptrace refusal is in the kernel's Yama and `prctl` pages; the `/proc` ownership change is only
  mentioned there, with no detail.
- `/proc/<pid>/cmdline` being world-readable and what `hidepid` changes.
- Native-messaging manifest paths per browser. They are not used in v1 (the bridge uses loopback),
  but the optional relay tier will need them.
- Evolution Data Server bus names and interface versions; Akonadi.
- The Desktop Notifications "inhibited" and GNOME `show-banners` Do Not Disturb signals.
- The `/.flatpak-info` file location; Snap interface names (`password-manager-service`,
  `audio-record`, `fuse-support`). Snap is not a supported format; it is not designed here.
- The `AT-SPI` enabling setting (`org.a11y.Status`).
- SELinux `execmem` and `execheap` denials on JIT-style runtimes.
- The compositor configuration syntax for sway, Hyprland, niri and COSMIC bindings and autostart.
- That `rpm -V` and `dpkg --verify` give a usable extra check on the engine tree.

## Alternatives considered

Where an alternative and the main design differ, the file follows the main design, except where a bullet says otherwise.

- **Sandbox order.** Alternative: Landlock first with an allowlist, bubblewrap second, because
  bubblewrap needs unprivileged user namespaces, which Ubuntu 24.04 restricts. Main design:
  bubblewrap first (Form A), Landlock plus seccomp where bubblewrap cannot start (Form B). Not chosen:
  Landlock cannot express "everything in home except `~/.moe`" or hide a path, so it gives a
  weaker profile than the Mac's. Bubblewrap can put a tmpfs over `~/.moe`. Form B stays as the
  fallback, as an allowlist.
- **systemd unit for the service.** Alternative: run the service as a `systemd --user` unit
  (`KillMode=control-group`). Not chosen for v1: the shell owns the service as a child, which works
  on every init and needs no unit file; headless mode, which would need one, is later.
- **Browser bridge transport.** Alternative: Unix sockets in `$XDG_RUNTIME_DIR/harbor/bridge/`, a
  `harbor-native-host` process started by the browser over native messaging, peer check by
  `SO_PEERCRED` plus `/proc/<pid>/exe` equal to the installed host path. Main design: loopback port
  with HMAC frames and a pairing code. Not chosen: Ubuntu's default Firefox is a Snap and Flatpak
  browsers are sandboxed, and no way was found for them to reach a host process.
  The exe-path check is also only as strong as the install directory's permissions.
- **Runtime directory fallback.** Alternative: `/tmp/harbor-<uid>` when `XDG_RUNTIME_DIR` is unset.
  Main design: `$XDG_STATE_HOME/harbor/run`, never `/tmp`. Not chosen: `/tmp` is shared and symlink-raceable.
- **Engine key.** Alternative: an argv key is readable from `/proc/<pid>/cmdline`, so use a key file or
  descriptor. Main design: `--api-key`. This file departs from the main design and uses
  `--api-key-file`, which the llama.cpp server README lists; the main design needs the same edit.
- **Release signing.** An alternative adds `cosign sign-blob --bundle` (keyless, through CI OIDC) for
  tarballs, plus SBOM, as a second signature. Main design: OpenPGP and CI provenance only. Not
  chosen for v1: it needs the public Sigstore service to verify unless the bundle is checked
  offline. It can be added beside the OpenPGP signature without changing the design.
- **Single instance.** Alternative: hand-written `org.freedesktop.Application` and an `flock`. Main
  design: `Gio.Application`, which exports the same interface. Kept as one: `Gio.Application`
  with the `flock` as backstop.
- **Secret backends.** `keyring` (implicit backend choice, no attribute search), `secret-tool`
  (a fork per read, separate package on Debian and Ubuntu), libsecret through PyGObject (heavy;
  right if the app side wants the Flatpak portal for free), the KWallet API (now a translation
  layer over Secret Service), `systemd-creds` (host key is root-only; `--user` only from systemd
  256). Not chosen for the reasons in the brackets.
- **Vault.** `fscrypt` (ext4, f2fs, UBIFS and CephFS only; cannot encrypt a non-empty directory in
  place; `fscrypt setup` needs root; no btrfs or XFS, the defaults on Fedora and openSUSE). LUKS
  loop file through udisks2 (polkit prompt, mounts under `/run/media`, not `~/.moe`).
  `systemd-homed` (whole-account feature; detect and say so). SQLCipher or `age` per store (a
  rewrite of ten or more stores; the only option that works in Flatpak, so a possible later
  Flatpak-only path). eCryptfs and EncFS (deprecated or insecure). `flatpak-spawn --host` to run
  gocryptfs (needs a sandbox escape). Not chosen.
- **Abstract Unix sockets** for the backend or bridge: permissions and umask do not apply, so every
  connection would need a peer check, and Landlock restricts them only from ABI 6 (Form B uses seccomp for sockets instead).
- **Dropping the app key once peer credentials are used.** Not chosen: any process of the same user
  can connect to a 0600 socket; the key still separates Harbor's shell from other same-user code.
- **Pidfd poll alone** for the parent watch: race-free but needs Linux 5.3 and a second code path.
  Used where available as an addition.
- **Akonadi and reading other apps' stores** (Thunderbird, GNOME Calendar) for calendar, contacts
  and mail: unstable API or private storage; the calendar and mail subsystems use provider APIs.

## Sources

Confirmed from a fetched page:

- unix(7), pathname vs abstract sockets, `SO_PEERCRED`: https://man7.org/linux/man-pages/man7/unix.7.html
- `PR_SET_PDEATHSIG`: https://man7.org/linux/man-pages/man2/PR_SET_PDEATHSIG.2const.html
- XDG Base Directory specification (runtime dir rules, defaults): http://specifications.freedesktop.org/basedir/latest/
- Host app registration for portals: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.host.portal.Registry.html
- How unsandboxed app ids are derived, and what fails without one: https://blogs.gnome.org/ignapk/?p=69
- Secret portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Secret.html
- SecretStorage 3.5.0: https://pypi.org/project/SecretStorage/
- `keyring` backend selection: https://pypi.org/project/keyring/
- KWallet, `ksecretd` and oo7: https://planet.kde.org/marco-martin-2026-01-30-kwallet-secretservice-oo7-the-story-so-far/
- Fedora oo7 change: https://fedoraproject.org/wiki/Changes/oo7_Secrets_Service_Provider
- `systemd-creds`: https://www.freedesktop.org/software/systemd/man/latest/systemd-creds.html
- gocryptfs manual: https://raw.githubusercontent.com/rfjakob/gocryptfs/master/Documentation/MANPAGE.md
- gocryptfs releases: https://github.com/rfjakob/gocryptfs/releases
- gocryptfs packages per distro: https://repology.org/project/gocryptfs/versions
- fscrypt (kernel): https://www.kernel.org/doc/html/latest/filesystems/fscrypt.html
- fscrypt tool: https://github.com/google/fscrypt
- Flatpak sandbox permissions: https://docs.flatpak.org/en/latest/sandbox-permissions.html
- `systemd-homed`: https://www.freedesktop.org/software/systemd/man/latest/systemd-homed.service.html
- Portal list (no calendar, contacts or microphone portal): https://flatpak.github.io/xdg-desktop-portal/docs/
- Notification portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Notification.html
- Camera portal page: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Camera.html
- Screenshot portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Screenshot.html
- ScreenCast portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.ScreenCast.html
- GlobalShortcuts portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.GlobalShortcuts.html
- Background portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Background.html
- Landlock user-space API: https://docs.kernel.org/userspace-api/landlock.html
- Yama `ptrace_scope` and dumpable: https://www.kernel.org/doc/html/latest/admin-guide/LSM/Yama.html
- ptrace access mode checks: https://man7.org/linux/man-pages/man2/ptrace.2.html
- `PR_SET_DUMPABLE`: https://man7.org/linux/man-pages/man2/PR_SET_DUMPABLE.2const.html
- `/proc/pid/exe` permission: https://man7.org/linux/man-pages/man5/proc_pid_exe.5.html
- xdg-desktop-portal 1.21 release notes: https://newreleases.io/project/github/flatpak/xdg-desktop-portal/release/1.21.0
- gocryptfs-xray: https://raw.githubusercontent.com/rfjakob/gocryptfs/master/Documentation/MANPAGE-XRAY.md
- gocryptfs `init_dir.go`: https://raw.githubusercontent.com/rfjakob/gocryptfs/master/init_dir.go
- llama.cpp server README: https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md
- uvicorn `server.py`: https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/server.py
- Desktop Entry D-Bus activation: http://specifications.freedesktop.org/desktop-entry/latest/dbus.html
- KDE Screenshot portal prompt: https://bugs.kde.org/show_bug.cgi?id=495781
- SecretStorage collection API: https://secretstorage.readthedocs.io/en/latest/collection.html
- Fedora oo7 change (accepted for Fedora 45): https://fedoraproject.org/wiki/Changes/oo7_Secrets_Service_Provider
- `cryptography` changelog (ML-DSA from 48): https://cryptography.io/en/latest/changelog/
- `cryptography` ML-DSA API: https://cryptography.io/en/latest/hazmat/primitives/asymmetric/mldsa/
- OpenSSL 3.5 notes: https://openssl-library.org/news/openssl-3.5-notes
- OpenSSL package versions: https://repology.org/project/openssl/versions
- liboqs-python: https://github.com/open-quantum-safe/liboqs-python
- Debian third-party repository rules: https://wiki.debian.org/DebianRepository/UseThirdParty
- Flatpak repository signing: https://docs.flatpak.org/en/latest/hosting-a-repository.html
- cosign blob signing: https://docs.sigstore.dev/cosign/signing/signing_with_blobs/

Search snippet only (not read in full; see "Not yet proven"):

- `SO_PEERPIDFD` patch series: https://lore.kernel.org/all/20230321183342.617114-3-aleksandr.mikhalitsyn@canonical.com/
- Secret Service specification: http://specifications.freedesktop.org/secret-service/latest/
- Flatpak and FUSE mounts: https://lists.freedesktop.org/archives/flatpak/2021-April/002121.html
- xdg-desktop-portal 1.21 release notes: https://newreleases.io/project/github/flatpak/xdg-desktop-portal/release/1.21.0
- niri GlobalShortcuts report: https://github.com/niri-wm/niri/pull/4744
- Ubuntu user-namespace restriction: https://discourse.ubuntu.com/t/understanding-apparmor-user-namespace-restriction/58007
- Ubuntu 26.04 post-quantum support: https://discourse.ubuntu.com/t/post-quantum-support-in-the-upcoming-26-04-lts/76840
- RPM 6.0 change: https://fedoraproject.org/wiki/Changes/RPM-6.0
