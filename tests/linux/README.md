# Tests for the Linux build

Each part keeps its tests in its own folder, `tests/linux/<part>/`, so twelve branches do
not edit the same files.

| File | Runs |
|---|---|
| `tests/linux/<part>/test_*.py` | In the whole suite (programs missing, so live tests skip) and in the `linux-live` job (programs installed). Python 3.13 with the service's packages. |
| `tests/linux/<part>/check_*.py` | Only in `linux-live`, on `/usr/bin/python3`: for tests that import `gi`. `DISPLAY` names an empty X screen (Xvfb) of the file's own; the `sway` and `x11` fixtures start others. The service's packages are not there. `harbor_shell` and `tests.linux` can be imported. |
| `tests/linux/<part>/apt.txt` | Ubuntu 24.04 packages your live tests need beyond [apt.txt](apt.txt), one a line. |
| `tests/linux/<part>/simqa.txt` | Every `test_*.py` you add anywhere, one path a line. This is your part of the Simulation QA manifest; a test not listed fails it. `check_*.py` files are not listed. |

Add an empty `__init__.py` to the folder.

## Fixtures

They come from [conftest.py](conftest.py) and need no import. A missing program skips the
test, except in `linux-live`, where it fails.

| Fixture | Gives |
|---|---|
| `on_linux` | `service.hostplatform` says Linux. Without it the suite acts as a Mac, on any host. |
| `session_bus`, `system_bus` | A private D-Bus, already in this process's environment. `bus.mock("upower", {"OnBattery": True})` starts a python-dbusmock template; `bus.mock_object(name, path, interface)` starts an empty one; `bus.call(name, path, method, *gvariant_text)` calls a method; `bus.env` is for programs you start. |
| `fake_openai` | An OpenAI-style server at `.base_url`. Script it with `.reply(text)`, `.reply_tool(name, arguments)` and `.fail(status)`; unscripted requests get a fixed answer. `.requests` holds every chat request. Any key is accepted; `FakeOpenAI(key=…)` checks one. |
| `mail_server` | Dovecot: `.port`, `.user`, `.password`, `.deliver(bytes, name)`. No TLS. |
| `tls_mail_server` | The same with TLS: STARTTLS on `.port`, encrypted from the start on `.tls_port`. `.authority` is the certificate file to trust; the name is `localhost`. |
| `smtp_server` | Accepts mail after sign-in and keeps it in `.messages`. |
| `dav_server` | Radicale, for CalDAV and CardDAV: `.url`, `.user`, `.password`. |
| `sway`, `x11` | A headless screen, 1440 by 900. Start programs with `{**os.environ, **sway.env}`. `.screenshot("day-empty")` saves a picture; `sway.msg(...)` is swaymsg. |
| `screen` | Runs the test once on each of the two. |

Pictures are in the run's `linux-screenshots` artifact. Name them `<part>-<what>`:

```sh
gh run download <run id> -R adjad/Harbor -n linux-screenshots -D shots
```

## What runs when

| | Suite and live tests | x86-64 package | arm64 package | Model smoke |
|---|---|---|---|---|
| Push to `linux/<part>` | yes | yes | no | when the launcher, engine, agent, tools or packaging changed since `linux/full` |
| Pull request, `linux/full`, `main` | yes | yes | yes | yes |

A push to a branch that has an open pull request runs nothing twice: the push run stops, and
the pull request's run checks the same commit. **Such a push run is green and proves nothing: it ran only
`plan`.** Read the pull request's run, and check that each job you rely on really ran. `linux-tests` is the one result to read for
the suite and the live tests.

## The packages on real distributions

`linux-distros` installs the `.deb`, `.rpm` and Arch package in containers of Ubuntu 24.04,
Debian 13, Fedora, openSUSE and Arch, asks a question through the whole service, opens the
window and removes Harbor again ([try_package.sh](packages/try_package.sh)). It runs on pull
requests, `main` and `linux/full`, and on a part's branch that changes the packaging.

On `linux/full`, nightly on `main`, and on a branch or pull request that changes the GNOME extension, the Wayland
helper or the card's surface, it also opens the window on GNOME Shell and KWin, on Ubuntu 24.04
and on the newest Fedora ([try_desktop.sh](packages/try_desktop.sh)). Both draw to a virtual
screen without a GPU. Pictures and logs are in the `linux-distros` artifact.
One combination is allowed to fail, Fedora with KWin, and only for the reason written in
[pictures.sh](packages/pictures.sh). The job summary names it, and it turns red once it works.

`timings.json` balances the suite's three shares. Refresh it now and then with
`python tests/linux/run.py timings <folder of downloaded logs>`.

## A workflow of your own

Agree it with the `release` part first: twelve branches share 20 runners. A test
(`tests/test_helper_provenance.py`) holds every `linux-*.yml` to these rules:

- `permissions: {contents: read}`, no secret and no environment. No job calls another workflow
  (`uses:` on the job itself), since nothing would check that one's steps.
- Actions pinned by their full commit.
- Python packages only with
  `python -m pip install --require-hashes --only-binary=:all: -r build-support/requirements-linux-test.lock`.
- In each job at most one `sudo apt-get update`, then at most one
  `sudo apt-get install --no-install-recommends -y` with plain package names on the same line.
  `$packages` is allowed there too, if the line directly before is
  `packages="$(python tests/linux/run.py packages)"`.
- No other installer (`dpkg`, `snap`, `flatpak`, `pipx` and the like), also not inside `bash -c`.
