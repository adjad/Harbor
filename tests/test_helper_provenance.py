"""Immutable helper inputs and exact-head CI; all external actions are synthetic."""
import hashlib
import json
from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/mac-mini"))
import node_prep as prep

SHA = "a" * 40
INPUTS = {prep.HELPER_INPUTS[0]: b"// reviewed credentials\n",
          prep.HELPER_INPUTS[1]: b"// reviewed helper\n",
          prep.HELPER_INPUTS[2]: b'{"ci_swift":"6.1.2"}'}


@pytest.fixture
def adapter(monkeypatch):
    state = {"calls": [], "dirty": b"", "head": SHA, "checks": 0}
    def run(argv, **kwargs):
        state["calls"].append(argv)
        if argv[:3] == ["/usr/bin/git", "-C", str(ROOT)]:
            if argv[3:] == ["rev-parse", "HEAD"]:
                state["checks"] += 1
                if state.get("on_check"):
                    state["on_check"](state)
                return state["head"].encode()
            if argv[3:] == ["status", "--porcelain", "--untracked-files=all"]:
                return state["dirty"]
            if argv[3] == "show":
                source, name = argv[4].split(":", 1)
                assert source == SHA
                return INPUTS[name]
        if argv == ["/usr/bin/swiftc", "--version"]:
            return state.get("compiler", b"Apple Swift version 6.1.2")
        if argv[0] == "/usr/bin/swiftc" and "-parse-as-library" in argv:
            paths = list(map(Path, argv[argv.index("-module-cache-path") + 2:-2]))
            assert len(paths) == 2
            for name, path in zip(prep.HELPER_INPUTS, paths):
                assert not path.is_relative_to(ROOT)
                assert path.read_bytes() == INPUTS[name]
            state["binary"] = Path(argv[-1])
            state["binary"].write_bytes(b"signed synthetic binary")
            if state.get("compiled"):
                state["compiled"](paths, state)
            return b""
        if argv[0] == "/usr/bin/codesign":
            return b""
        if argv[-1] == "protocol-version":
            if state.get("during_verify"):
                state["during_verify"](Path(argv[0]))
            return b"harbor-mini-helper-v2\n"
        pytest.fail("unexpected external action: " + str(argv))
    monkeypatch.setattr(prep, "run", run)
    return state


@pytest.mark.parametrize("failure", ["missing", "short", "head", "tracked", "untracked"])
def test_init_pin_precedes_all_initialization_mutations(tmp_path, monkeypatch, adapter, failure):
    monkeypatch.setattr(prep.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(prep, "private_moe", lambda *a, **k: pytest.fail("premature migration"))
    monkeypatch.setattr(prep, "read_json", lambda *a: pytest.fail("premature settings read"))
    if failure == "head": adapter["head"] = "b" * 40
    if failure in {"tracked", "untracked"}: adapter["dirty"] = b" M tracked" if failure == "tracked" else b"?? injected"
    pin = None if failure == "missing" else "abc" if failure == "short" else SHA
    with pytest.raises(prep.Refused):
        prep.keychain("init", expected_source=pin)
    assert not list(tmp_path.iterdir())


def test_applied_init_cli_forwards_reviewed_sha(monkeypatch):
    seen = []
    monkeypatch.setattr(prep, "keychain", lambda command, **kwargs: seen.append((command, kwargs)) or b'{"credentials":"ready"}')
    assert prep.main(["init-primary", "--live", "--apply", "--source-sha", SHA]) == 0
    assert seen == [("init", {"expected_source": SHA})]


def test_helper_receipt_uses_immutable_compile_snapshot(tmp_path, adapter):
    directory = tmp_path / "provisioning"
    prep.prepare_helper(directory, expected_source=SHA)
    record = json.loads((directory / "helper.json").read_text())
    assert record["schema_version"] == 3 and record["source_commit"] == SHA
    assert record["sources"] == {name: hashlib.sha256(data).hexdigest() for name, data in INPUTS.items()}
    assert prep.verify_helper(directory, expected_source=SHA) == directory / "harbor-keychain-helper"
    assert not list(tmp_path.glob(".helper-inputs-*"))
    generation = tmp_path / ".credential-generation"
    assert re.fullmatch(r"[0-9a-f]{64}", generation.read_text())
    assert generation.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("failure", ["compile_input", "checkout", "staged_binary", "published_binary", "verify_binary",
                                     "publication_head", "acceptance_head"])
def test_mutation_never_reaches_acceptance(tmp_path, adapter, failure):
    directory = tmp_path / "provisioning"
    if failure == "compile_input":
        adapter["compiled"] = lambda paths, state: paths[0].write_bytes(b"changed after compiler")
    elif failure == "checkout":
        adapter["compiled"] = lambda paths, state: state.update(dirty=b" M source")
    elif failure == "verify_binary":
        adapter["during_verify"] = lambda binary: binary.write_bytes(b"changed during verification")
    elif failure in {"publication_head", "acceptance_head"}:
        def change_head(state):
            if state["checks"] == (4 if failure == "publication_head" else 5):
                state["head"] = "b" * 40
        adapter["on_check"] = change_head
    else:
        def mutate(state):
            # wrapper + transaction + post-compile + prepublication + preacceptance
            if state["checks"] == (4 if failure == "staged_binary" else 5):
                target = state["binary"] if failure == "staged_binary" else directory / "harbor-keychain-helper"
                target.write_bytes(b"changed candidate")
        adapter["on_check"] = mutate
    with pytest.raises(prep.Refused):
        prep.prepare_helper(directory, expected_source=SHA, accept=lambda binary: pytest.fail("unverified acceptance"))
    assert not directory.exists()
    assert not list(tmp_path.glob(".helper-inputs-*"))


def test_compiler_version_is_exact_not_prefix(tmp_path, adapter):
    adapter["compiler"] = b"Apple Swift version 6.1.20"
    with pytest.raises(prep.Refused, match="unqualified_helper_compiler"):
        prep.prepare_helper(tmp_path / "provisioning", expected_source=SHA)
    assert "binary" not in adapter


def test_public_helper_transaction_holds_exclusive_lock(tmp_path, monkeypatch, adapter):
    from contextlib import contextmanager
    held = []
    @contextmanager
    def lock(parent):
        assert parent == tmp_path
        held.append(True)
        try:
            yield
        finally:
            held.pop()
    monkeypatch.setattr(prep, "provisioning_lock", lock)
    original_rotate = prep.rotate_credential_generation
    def rotate(parent):
        assert held
        original_rotate(parent)
    monkeypatch.setattr(prep, "rotate_credential_generation", rotate)
    prep.prepare_helper(tmp_path / "provisioning", expected_source=SHA,
                        accept=lambda binary: held or pytest.fail("unlocked acceptance"))
    assert not held


@pytest.mark.parametrize("mutation", ["legacy", "source", "input", "binary"])
def test_receipt_tampering_blocks_reuse(tmp_path, adapter, mutation):
    directory = tmp_path / "provisioning"
    prep.prepare_helper(directory, expected_source=SHA)
    path = directory / "helper.json"
    record = json.loads(path.read_text())
    if mutation == "legacy": record["schema_version"] = 2
    if mutation == "source": record["source_commit"] = "b" * 40
    if mutation == "input": record["sources"][prep.HELPER_INPUTS[0]] = "b" * 64
    if mutation == "binary": record["sha256"] = "b" * 64
    path.write_text(json.dumps(record))
    with pytest.raises(prep.Refused):
        prep.verify_helper(directory, expected_source=SHA)


def test_failed_acceptance_keeps_rotated_generation(tmp_path, adapter):
    path = tmp_path / ".credential-generation"
    path.write_text("f" * 64)
    before = path.read_bytes()
    def refuse(binary):
        assert path.read_bytes() != before
        assert (tmp_path / ".helper-transaction.json").is_file()
        raise prep.Refused("synthetic failed acceptance")
    with pytest.raises(prep.Refused, match="helper_recovery_required"):
        prep.prepare_helper(tmp_path / "provisioning", expected_source=SHA, accept=refuse)
    assert path.read_bytes() != before


def test_regression_workflow_asserts_exact_head():
    import yaml
    document = yaml.safe_load((ROOT / '.github/workflows/regression-gate.yml').read_text())
    steps = document['jobs']['python-regressions']['steps']
    install = next(step['run'] for step in steps if step.get('name') == 'Install test dependencies')
    assert '--require-hashes' in install and 'build-support/requirements-test.lock' in install
    workflow = (ROOT / ".github/workflows/regression-gate.yml").read_text()
    pin = "${{ github.event.pull_request.head.sha || github.sha }}"
    assert "ref: " + pin in workflow
    assert "CANDIDATE_SHA: " + pin in workflow
    assert 'test "$(git rev-parse HEAD)" = "$CANDIDATE_SHA"' in workflow


LOCKED_PIP_ARGS = ['--require-hashes', '--only-binary=:all:', '-r', 'build-support/requirements-test.lock']
# Linux workflows alone may install their own hash lock (no Apple-only packages) and, once a
# job, packages of the runner's own distribution by name: the desktop and account programs the
# Linux tests drive, signed by the distribution. In exchange they hold nothing worth taking:
# linux_workflow_is_harmless() wants no secret and no write permission in them.
# These rules catch accidents, not a hostile author: `curl … | sh`, a script the workflow runs or a
# name built in a variable would pass, so a person still reads every change to a workflow.
LINUX_WORKFLOW = 'linux-build.yml'
LINUX_LOCKED_PIP_ARGS = ['--require-hashes', '--only-binary=:all:', '-r', 'build-support/requirements-linux-test.lock']
LINUX_APT_INSTALL = ['sudo', 'apt-get', 'install', '--no-install-recommends', '-y']
LINUX_APT_LINE = [*LINUX_APT_INSTALL, 'python3-gi', 'python3-gi-cairo', 'gir1.2-gtk-4.0', 'xvfb', 'xauth']
LINUX_APT_UPDATE_LINE = ['sudo', 'apt-get', 'update']
# The live tests' list is kept in tests/linux/apt.txt and tests/linux/<part>/apt.txt. run.py
# refuses any entry that is not a plain package name.
LINUX_APT_LIST = ['packages=$(python tests/linux/run.py packages)']
LINUX_APT_LIST_LINE = [*LINUX_APT_INSTALL, '$packages']
# No option, path, address, version, other suite, or the trailing - that removes a package.
DISTRIBUTION_PACKAGE = r'[a-z0-9][a-z0-9.+-]*[a-z0-9.+]'
# A job in a container (a newer release than the runners have) is root there and has no sudo. It may
# use the same two lines without sudo, and only in an image pinned by digest, so that what the
# packages are installed into is known; the image's own archive signs them, as on the runner.
LINUX_ROOT_APT_INSTALL = LINUX_APT_INSTALL[1:]
LINUX_ROOT_APT_UPDATE_LINE = LINUX_APT_UPDATE_LINE[1:]
PINNED_IMAGE = r'[a-z0-9][a-z0-9./_-]*@sha256:[0-9a-f]{64}'


def container_image(job):
    """The image a job runs in, or None on the plain runner."""
    container = job.get('container')
    return container.get('image') if isinstance(container, dict) else container


def is_linux_workflow(name):
    import re
    return name is not None and re.fullmatch(r'linux-[a-z-]+\.yml', name) is not None


def _names_a_secret(value):
    """`secrets` in an expression or as a key. GitHub reads both without regard to case. This is the
    parsed file, so comments do not count, and neither does the word in an ordinary command."""
    import re
    if isinstance(value, dict):
        return any(str(key).lower() == 'secrets' or _names_a_secret(str(key)) or _names_a_secret(item)
                   for key, item in value.items())
    if isinstance(value, list):
        return any(_names_a_secret(item) for item in value)
    # From ${{ to the end, not to the first }}, which may sit inside a quoted string. A bare `if:`
    # is an expression too, so there the context's own spelling counts anywhere.
    text = str(value)
    return (re.search(r'\$\{\{.*\bsecrets\b', text, re.I | re.S) is not None
            or re.search(r'\bsecrets\s*(\.\s*\w|\[)|\(\s*secrets\s*\)', text, re.I) is not None)


def linux_workflow_is_harmless(document):
    """No secret is named, no token can write (workflow or job), it never runs a stranger's
    code with the repository's rights, and it trusts no package source but the runner's own."""
    import re
    triggers = document.get('on', document.get(True)) or {}      # YAML reads a bare `on` as true
    # workflow_call would let a release workflow run one with its own rights.
    if {'pull_request_target', 'workflow_run', 'workflow_call'} & set([triggers] if isinstance(triggers, str) else triggers):
        return False
    if re.search(r'/etc/apt\b|add-apt-repository|apt-key|sources\.list|apt\.conf', str(document['jobs'])):
        return False
    if _names_a_secret(document) or document.get('permissions') != {'contents': 'read'}:
        return False
    if any('uses' in job for job in document['jobs'].values()):     # a called workflow's steps go unread
        return False
    return all(isinstance(job.get('permissions', {}), dict)
               and set(job.get('permissions', {}).values()) <= {'read'}
               and 'environment' not in job for job in document['jobs'].values())


# The jobs that make what people download: the compiled parts (in a pinned container), the archive, then
# the .deb, .rpm and Arch packages. A distribution package there would change what ships without showing
# in any lock. They are all in linux-build.yml; no other workflow may run these programs.
PACKAGING_JOBS = {'linux-native': 'build_native.py', 'linux-package': 'build_tarball.py',
                  'linux-distros': 'build_packages.py'}


def assert_packaging_jobs_install_nothing(document):
    import re
    jobs = document['jobs']
    for name, program in PACKAGING_JOBS.items():
        assert name in jobs, f'the packaging job {name} is gone; if it was renamed, rename it here'
        assert program in str(jobs[name]), f'{name} no longer runs {program}'
        assert not {'container', 'services'} & set(jobs[name]), f'{name} runs on the plain runner'
        for step in jobs[name]['steps']:
            words = re.split(r'[^A-Za-z0-9_.+-]+', re.sub(r'(?m)(^|\s)#.*$', '', str(step.get('run', ''))))
            found = {'apt', 'apt-get', 'aptitude', 'dpkg', 'snap', 'flatpak', 'pip', 'pip3', 'pipx', 'conda',
                     'gdebi', 'brew', 'npm', 'cargo', 'gem', 'uv'} & set(words)
            assert not found, f'{name} builds what people download and may not install with {sorted(found)}'
    for name, job in jobs.items():
        for program in PACKAGING_JOBS.values():
            assert name in PACKAGING_JOBS or program not in str(job), f'{name} builds a package too; add it here'


def assert_builds_no_package(document):
    for name, job in document['jobs'].items():
        for program in PACKAGING_JOBS.values():
            assert program not in str(job), f'{name} runs {program}: what people download is built in {LINUX_WORKFLOW}'


def assert_no_job_calls_a_linux_workflow(document):
    for name, job in document['jobs'].items():
        called = str(job.get('uses', '')).split('@')[0].rsplit('/', 1)[-1].lower()
        assert not called.startswith('linux-'), f'{name} would run a Linux workflow with its own rights'


def _is_distribution_install(tokens, step_lines, root=False):
    import re
    if tokens == LINUX_APT_LIST_LINE and not root:
        return step_lines[-2:-1] == [LINUX_APT_LIST]      # directly before, so nothing changes it between
    install = LINUX_ROOT_APT_INSTALL if root else LINUX_APT_INSTALL
    names = tokens[len(install):]
    return (tokens[:len(install)] == install and bool(names)
            and all(re.fullmatch(DISTRIBUTION_PACKAGE, name) for name in names))


def _commands(script):
    """A script's lines, with a quoted argument that spans lines kept whole. Each line is still read
    alone when it can be, so a quote opened in a comment cannot hide what follows it."""
    import shlex
    pending = []
    for line in script.splitlines():
        pending.append(line)
        try:
            shlex.split('\n'.join(pending), comments=True)
        except ValueError:
            continue
        yield '\n'.join(pending)
        pending = []
    if pending:
        raise ValueError('a quote is never closed: ' + pending[0])


def release_install_inventory(document, workflow=None):
    """Inventory workflow package installs; only the canonical locked form passes."""
    import re
    import shlex
    linux = is_linux_workflow(workflow)
    inventory = []
    for job_name, job in document['jobs'].items():
        apt_lines = apt_updates = 0
        image = container_image(job)
        root = linux and image is not None
        for step in job.get('steps', []):
            if 'uses' in step:
                assert re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}', step['uses'])
            step_lines = []
            for line in _commands(step.get('run', '')) if linux else step.get('run', '').splitlines():
                tokens = shlex.split(line, comments=True)
                if not tokens: continue
                step_lines.append(tokens)
                installers = {'pip', 'pip3', 'uv', 'npm', 'yarn', 'pnpm', 'brew', 'apt', 'apt-get', 'gem', 'cargo'}
                words = tokens
                if linux:       # also inside a quoted command, such as bash -c "apt-get install x"
                    installers |= {'dpkg', 'snap', 'flatpak', 'aptitude', 'pipx', 'conda', 'gdebi'}
                    words = [word for token in tokens for word in re.split(r'[^A-Za-z0-9_.+/-]+', token)]
                if not any(Path(word).name in installers for word in words): continue
                if root and tokens[:1] != ['sudo']:
                    assert re.fullmatch(PINNED_IMAGE, str(image)), (
                        f'{job_name} installs as root in {image}: pin the image by digest')
                if linux and _is_distribution_install(tokens, step_lines, root):
                    apt_lines += 1
                    assert apt_lines == 1, 'a Linux job may install distribution packages once'
                elif linux and tokens == (LINUX_ROOT_APT_UPDATE_LINE if root else LINUX_APT_UPDATE_LINE):
                    apt_updates += 1
                    assert apt_updates == 1 and apt_lines == 0, (
                        'a Linux job may refresh the package index once, before its install')
                else:
                    assert tokens[1:4] == ['-m', 'pip', 'install']
                    assert tokens[4:] == (LINUX_LOCKED_PIP_ARGS if linux else LOCKED_PIP_ARGS)
                inventory.append((job_name, step.get('name'), tuple(tokens)))
    return inventory


def test_all_release_workflow_package_execution_is_pinned_and_hash_locked():
    import yaml
    inventories = {}
    for path in sorted((ROOT / '.github/workflows').glob('*.yml')):
        document = yaml.safe_load(path.read_text())
        inventories[path.name] = release_install_inventory(document, path.name)
        assert_no_job_calls_a_linux_workflow(document)
        if path.name == LINUX_WORKFLOW:
            assert_packaging_jobs_install_nothing(document)
        else:
            assert_builds_no_package(document)
        if is_linux_workflow(path.name):
            assert linux_workflow_is_harmless(document), path.name
    assert inventories['harbor-build.yml'] and inventories['regression-gate.yml']
    linux = {tokens for _job, _step, tokens in inventories[LINUX_WORKFLOW]}
    assert linux == {('python', '-m', 'pip', 'install', *LINUX_LOCKED_PIP_ARGS), tuple(LINUX_APT_LINE),
                     tuple(LINUX_APT_LIST_LINE), tuple(LINUX_APT_UPDATE_LINE)}
    # The card's pictures and live tests. They need the distribution's GTK and nothing from PyPI.
    # In a container job (see LINUX_ROOT_APT_INSTALL) without sudo.
    shell = [tokens for _job, _step, tokens in inventories['linux-shell.yml']]
    assert shell and all(tokens[:2] == ('sudo', 'apt-get') or tokens[:1] == ('apt-get',) for tokens in shell), shell


def _linux_build():
    import yaml
    return yaml.safe_load((ROOT / '.github/workflows' / LINUX_WORKFLOW).read_text())


@pytest.mark.parametrize('program', sorted(PACKAGING_JOBS.values()))
@pytest.mark.parametrize('workflow', ['linux-shell.yml', 'harbor-build.yml'])
def test_another_workflow_that_builds_a_package_is_refused(workflow, program):
    import yaml
    document = yaml.safe_load((ROOT / '.github/workflows' / workflow).read_text())
    assert_builds_no_package(document)
    next(job for job in document['jobs'].values() if 'steps' in job)['steps'].append({'run': f'python3 x/{program} --out y'})
    with pytest.raises(AssertionError, match='runs build_'):
        assert_builds_no_package(document)


@pytest.mark.parametrize('job', sorted(PACKAGING_JOBS))
@pytest.mark.parametrize('line', [
    'sudo apt-get update', 'sudo apt-get install --no-install-recommends -y gcc', "bash -c 'apt install gcc'",
    'sudo dpkg -i x.deb', '/usr/bin/apt-get install -y gcc', 'python -m pip install x'])
def test_an_install_in_a_packaging_job_is_refused(job, line):
    document = _linux_build()
    document['jobs'][job]['steps'].insert(1, {'run': line})
    with pytest.raises(AssertionError, match='may not install'):
        assert_packaging_jobs_install_nothing(document)


@pytest.mark.parametrize('job', sorted(PACKAGING_JOBS))
def test_a_packaging_job_that_is_renamed_missing_or_doubled_is_noticed(job):
    renamed, missing, doubled, inside = (_linux_build() for _ in range(4))
    renamed['jobs']['other'] = renamed['jobs'].pop(job)
    missing['jobs'].pop(job)
    doubled['jobs']['other'] = doubled['jobs'][job]
    inside['jobs'][job]['container'] = 'ubuntu:24.04'
    for document in (renamed, missing, doubled, inside):
        with pytest.raises(AssertionError):
            assert_packaging_jobs_install_nothing(document)


def test_no_workflow_may_call_a_linux_one():
    for uses in ('./.github/workflows/linux-build.yml', 'adjad/Harbor/.github/workflows/linux-build.yml@main'):
        with pytest.raises(AssertionError):
            assert_no_job_calls_a_linux_workflow({'jobs': {'a': {'uses': uses}}})
    plain = {'permissions': {'contents': 'read'}, 'jobs': {'a': {'steps': []}}}
    for trigger in ('workflow_call', ['push', 'workflow_call'], {'workflow_call': None}):
        assert not linux_workflow_is_harmless({**plain, 'on': trigger})


def _linux_steps(*lines):
    return {'jobs': {'linux': {'steps': [{'run': line} for line in lines]}}}


LINUX_PIP_LINE = 'python -m pip install ' + ' '.join(LINUX_LOCKED_PIP_ARGS)


def test_linux_workflow_allows_exactly_its_lock_and_one_apt_line():
    inventory = release_install_inventory(_linux_steps(LINUX_PIP_LINE, ' '.join(LINUX_APT_LINE)), LINUX_WORKFLOW)
    assert [tokens for _job, _step, tokens in inventory] == [
        ('python', '-m', 'pip', 'install', *LINUX_LOCKED_PIP_ARGS), tuple(LINUX_APT_LINE)]


def test_linux_workflow_may_refresh_the_package_index_once_before_its_install():
    update, apt = ' '.join(LINUX_APT_UPDATE_LINE), ' '.join(LINUX_APT_LINE)
    # One step, as the workflow has it, or two.
    for document in (_linux_steps(update + '\n' + apt), _linux_steps(update, apt)):
        inventory = release_install_inventory(document, LINUX_WORKFLOW)
        assert [tokens for _job, _step, tokens in inventory] == [
            tuple(LINUX_APT_UPDATE_LINE), tuple(LINUX_APT_LINE)]
    for lines in ((apt, update), (update, update, apt), (update, apt, update)):
        with pytest.raises(AssertionError):
            release_install_inventory(_linux_steps(*lines), LINUX_WORKFLOW)


@pytest.mark.parametrize('command', [
    'sudo apt-get install --no-install-recommends -y',
    'sudo apt-get install --no-install-recommends -y ./harbor.deb',
    'sudo apt-get install --no-install-recommends -y /tmp/harbor.deb',
    'sudo apt-get install --no-install-recommends -y https://example.test/x.deb',
    'sudo apt-get install --no-install-recommends -y xvfb=1.0',
    'sudo apt-get install --no-install-recommends -y xvfb/noble-backports',
    'sudo apt-get install --no-install-recommends -y xvfb --allow-unauthenticated',
    'sudo apt-get install --no-install-recommends -y xvfb ca-certificates-',
    'sudo apt-get install --no-install-recommends -y xvfb; curl https://example.test/x',
    'sudo apt-get install --no-install-recommends -y xvfb && curl https://example.test/x',
    'sudo apt-get install --no-install-recommends -y xvfb | sh',
    'sudo apt-get install --no-install-recommends -y $(curl https://example.test/x)',
    'sudo apt-get install --no-install-recommends -y `cat list`',
    'sudo apt-get install --no-install-recommends -y $others',
    'sudo apt-get install --no-install-recommends -y $packages',
    'packages="$(curl https://example.test/list)"\nsudo apt-get install --no-install-recommends -y $packages',
    'packages=$(python tests/linux/run.py packages)\npackages="./x.deb"\n'
    'sudo apt-get install --no-install-recommends -y $packages',
    'bash -c "apt-get install x"', 'echo $(sudo apt-get install x)', 'sudo dpkg -i x.deb', 'sudo snap install x',
    'sudo apt-get install -y python3-gi gir1.2-gtk-4.0 xvfb xauth',
    'apt-get install --no-install-recommends -y python3-gi gir1.2-gtk-4.0 xvfb xauth',
    'sudo apt install --no-install-recommends -y python3-gi gir1.2-gtk-4.0 xvfb xauth',
    'apt-get update',
    'sudo apt-get update -y',
    'sudo apt-get update --allow-insecure-repositories',
    'sudo apt-get upgrade -y',
    'sudo apt-get dist-upgrade',
    'sudo apt update',
    'sudo apt-get update && sudo apt-get install -y curl',
    'python -m pip install --require-hashes --only-binary=:all: -r build-support/requirements-test.lock',
    'python -m pip install --require-hashes --only-binary=:all: -r build-support/requirements-linux-runtime.lock',
    'python -m pip install -r build-support/requirements-linux-test.lock',
    'python -m pip install --require-hashes --only-binary=:all: -r build-support/requirements-linux-test.in'])
def test_linux_workflow_rejects_any_other_install(command):
    with pytest.raises(AssertionError):
        release_install_inventory(_linux_steps(command), LINUX_WORKFLOW)


def _in_container(image, *lines):
    document = _linux_steps(*lines)
    document['jobs']['linux']['container'] = image
    return document


PINNED_UBUNTU = 'ubuntu@sha256:' + 'a' * 64


@pytest.mark.parametrize('image', [PINNED_UBUNTU, {'image': PINNED_UBUNTU, 'options': '--init'}])
def test_a_container_job_may_refresh_and_install_once_as_root(image):
    update, apt = ' '.join(LINUX_ROOT_APT_UPDATE_LINE), ' '.join(LINUX_ROOT_APT_INSTALL + ['gnome-shell', 'xvfb'])
    inventory = release_install_inventory(_in_container(image, update + '\n' + apt), 'linux-shell.yml')
    assert [tokens for _job, _step, tokens in inventory] == [
        tuple(LINUX_ROOT_APT_UPDATE_LINE), (*LINUX_ROOT_APT_INSTALL, 'gnome-shell', 'xvfb')]


@pytest.mark.parametrize('image,lines', [
    ('ubuntu:26.04', ['apt-get update', 'apt-get install --no-install-recommends -y xvfb']),
    ({'image': 'ubuntu:26.04'}, ['apt-get install --no-install-recommends -y xvfb']),
    (PINNED_UBUNTU, ['apt-get install --no-install-recommends -y xvfb', 'apt-get update']),
    (PINNED_UBUNTU, ['apt-get install --no-install-recommends -y xvfb', 'apt-get install --no-install-recommends -y git']),
    (PINNED_UBUNTU, ['apt-get install -y xvfb']),
    (PINNED_UBUNTU, ['apt-get install --no-install-recommends -y ./x.deb']),
    (PINNED_UBUNTU, ['apt-get install --no-install-recommends -y xvfb; curl https://example.test/x']),
    (PINNED_UBUNTU, ['packages=$(python tests/linux/run.py packages)',
                     'apt-get install --no-install-recommends -y $packages']),
    (PINNED_UBUNTU, ['apt-get update --allow-insecure-repositories']),
    (PINNED_UBUNTU, ['dpkg -i x.deb']),
    (None, ['apt-get update']), (None, ['apt-get install --no-install-recommends -y xvfb'])])
def test_a_root_install_is_refused_unless_pinned_canonical_and_in_a_container(image, lines):
    document = _in_container(image, *lines) if image else _linux_steps(*lines)
    with pytest.raises(AssertionError):
        release_install_inventory(document, 'linux-shell.yml')


def test_the_live_tests_list_is_the_one_run_py_checked():
    lines = 'packages="$(python tests/linux/run.py packages)"\n' + ' '.join(LINUX_APT_LIST_LINE)
    assert [tokens for _job, _step, tokens in release_install_inventory(_linux_steps(lines), LINUX_WORKFLOW)] == [
        tuple(LINUX_APT_LIST_LINE)]


@pytest.mark.parametrize('change', [
    {'permissions': {'contents': 'write'}}, {'permissions': None}, {'jobs': {'a': {'permissions': {'actions': 'write'}}}},
    {'on': {'pull_request_target': None}}, {True: ['push', 'workflow_run']}, {True: 'workflow_run'},
    {'jobs': {'a': {'steps': [{'run': 'echo deb http://example.test x main > /etc/apt/sources.list.d/x.list'}]}}},
    {'jobs': {'a': {'steps': [{'run': 'sudo add-apt-repository ppa:someone/thing'}]}}},
    {'jobs': {'a': {'permissions': 'write-all'}}}, {'jobs': {'a': {'environment': 'release'}}}])
def test_a_linux_workflow_with_anything_to_take_is_refused(change):
    plain = {'permissions': {'contents': 'read'}, 'jobs': {'a': {'permissions': {'pull-requests': 'read'}}}}
    assert linux_workflow_is_harmless(plain)
    assert not linux_workflow_is_harmless({**plain, **change})
    assert not linux_workflow_is_harmless({**plain, 'env': {'KEY': '${{ secrets.KEY }}'}})


@pytest.mark.parametrize('job', [
    {'env': {'KEY': '${{ SECRETS.KEY }}'}}, {'env': {'KEY': "${{ Secrets['KEY'] }}"}},
    {'steps': [{'run': "echo '${{ toJSON(secrets) }}'"}]}, {'steps': [{'if': "secrets.KEY != ''"}]},
    {'steps': [{'run': "echo ${{ format('}}', secrets.KEY) }}"}]},
    {'uses': './.github/workflows/other.yml'}, {'uses': 'someone/thing/.github/workflows/x.yml@main'},
    {'secrets': 'inherit'}])
def test_a_linux_job_that_reaches_for_a_secret_or_calls_another_workflow_is_refused(job):
    assert not linux_workflow_is_harmless({'permissions': {'contents': 'read'}, 'jobs': {'a': job}})


def test_the_word_secrets_in_a_command_is_not_a_secret():
    job = {'steps': [{'run': 'gnome-keyring-daemon --start --components=secrets'}]}
    assert linux_workflow_is_harmless({'permissions': {'contents': 'read'}, 'jobs': {'a': job}})


def test_a_linux_job_installs_distribution_packages_only_once():
    apt = ' '.join(LINUX_APT_LINE)
    with pytest.raises(AssertionError):
        release_install_inventory(_linux_steps(apt, apt), LINUX_WORKFLOW)


def test_an_install_inside_a_quoted_script_of_several_lines_is_refused():
    with pytest.raises(AssertionError):
        release_install_inventory(_linux_steps("bash -c '\n  sleep 1\n  sudo apt-get install -y curl'"), LINUX_WORKFLOW)
    assert release_install_inventory(_linux_steps("bash -c '\n  sleep 1\n  echo ready'"), LINUX_WORKFLOW) == []


@pytest.mark.parametrize('workflow', [None, 'harbor-build.yml', 'regression-gate.yml', 'linux-build.yaml', 'not-linux-build.yml'])
@pytest.mark.parametrize('command', [LINUX_PIP_LINE, ' '.join(LINUX_APT_LINE),
                                     ' '.join(LINUX_APT_UPDATE_LINE)])
def test_linux_install_lines_fail_in_any_other_workflow(workflow, command):
    with pytest.raises(AssertionError):
        release_install_inventory(_linux_steps(command), workflow)


@pytest.mark.parametrize('command', [
    'python -m pip install -r requirements-dev.txt',
    'python -m pip install -r build-support/requirements-test.lock',
    'python -m pip install --require-hashes -r build-support/requirements-test.lock',
    'python -m pip install --require-hashes --only-binary=:all: -r requirements-dev.txt',
    'python -m pip install --require-hashes --only-binary=:all: -r build-support/requirements-test.lock extra.whl',
    'python -m pip install --require-hashes --only-binary=:all: --no-binary=:all: -r build-support/requirements-test.lock',
    'uv pip install -r requirements-dev.txt', 'uv sync', 'npm ci', 'yarn add package',
    'npm install package', 'brew install package'])
def test_release_package_inventory_rejects_untrusted_execution(command):
    with pytest.raises(AssertionError):
        release_install_inventory({'jobs': {'release': {'steps': [{'run': command}]}}})


def test_release_package_inventory_rejects_floating_actions():
    with pytest.raises(AssertionError):
        release_install_inventory({'jobs': {'release': {'steps': [{'uses': 'actions/checkout@v4'}]}}})


def test_git_reads_ignore_ambient_redirection_and_replace_refs(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("GIT_DIR", "/synthetic/other-repository")
    monkeypatch.setenv("GIT_WORK_TREE", "/synthetic/other-tree")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "99")
    captured = {}
    def execute(argv, **kwargs):
        captured.update(kwargs["env"])
        return SimpleNamespace(returncode=0, stdout=b"synthetic", stderr=b"")
    monkeypatch.setattr(prep.subprocess, "run", execute)
    assert prep.run(["/usr/bin/git", "-C", str(ROOT), "show", SHA + ":" + prep.HELPER_INPUTS[0]]) == b"synthetic"
    assert "GIT_DIR" not in captured and "GIT_WORK_TREE" not in captured
    assert captured["GIT_NO_REPLACE_OBJECTS"] == "1"
    assert captured["GIT_CONFIG_COUNT"] == "1"
    assert captured["GIT_CONFIG_KEY_0"] == "core.fsmonitor" and captured["GIT_CONFIG_VALUE_0"] == "false"
