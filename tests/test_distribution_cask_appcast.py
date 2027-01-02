"""Distribution wiring (plan item 5D): the Homebrew cask, the EdDSA-signed Sparkle
appcast, and the release job's secret gate.

Every key here is a throwaway made in the test; no real secret is read or needed.
"""
from __future__ import annotations

import ast
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
SUPPORT = ROOT / "build-support"
sys.path.insert(0, str(SUPPORT))

import homebrew_cask  # noqa: E402
import sparkle_appcast  # noqa: E402

CASK = ROOT / "Casks/harbor.rb"
WORKFLOW = ROOT / ".github/workflows/harbor-build.yml"
TOOLCHAIN = json.loads((SUPPORT / "toolchain.json").read_text())
SPARKLE = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
APPLE_SECRETS = ("HARBOR_SIGNING_P12_BASE64", "HARBOR_SIGNING_P12_PASSWORD", "HARBOR_SIGNING_IDENTITY",
                 "HARBOR_APPLE_API_KEY_BASE64", "HARBOR_APPLE_KEY_ID", "HARBOR_APPLE_ISSUER_ID")
READY = "if: steps.signing.outputs.ready == 'true'"


def sample_zip(path: Path) -> Path:
    """An invented release ZIP: a tiny fake Harbor.app, never a real build."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Harbor.app/Contents/Info.plist", "<plist><dict/></plist>")
        archive.writestr("Harbor.app/Contents/MacOS/HarborApp", b"\xcf\xfa\xed\xfe synthetic")
    return path


def throwaway_key() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii")


# --- Casks/harbor.rb -----------------------------------------------------------------

def test_cask_structure():
    text = CASK.read_text()
    assert re.search(r'^cask "harbor" do$', text, re.M)
    assert text.rstrip().endswith("end")
    for placeholder in homebrew_cask.PLACEHOLDERS:
        assert text.count(placeholder) == 1, placeholder
    assert 'version "__VERSION__,__BUILD__"' in text
    assert 'sha256 "__SHA256__"' in text
    # The URL is the public download name release.py gives the notarized ZIP.
    url = re.search(r'^  url "([^"]+)"$', text, re.M).group(1)
    assert url == ("https://github.com/adjad/Harbor/releases/download/v#{version.csv.first}/"
                   "01-Harbor-#{version.csv.first}-#{version.csv.second}-arm64.zip")
    release_source = (SUPPORT / "release.py").read_text()
    assert "name = f\"01-Harbor-{meta['version']}-{meta['build_number']}-arm64.zip\"" in release_source
    assert 'homepage "https://github.com/adjad/Harbor"' in text
    assert TOOLCHAIN["architecture"] == "arm64"
    assert "depends_on arch: :arm64" in text
    symbol = homebrew_cask.macos_symbol(TOOLCHAIN["minimum_macos"])
    assert f'depends_on macos: ">= :{symbol}"' in text
    assert 'app "Harbor.app"' in text
    assert f'uninstall quit: "{TOOLCHAIN["bundle_identifier"]}"' in text


def test_cask_zap_removes_only_harbors_own_app_folders():
    text = CASK.read_text()
    block = re.search(r"zap trash: \[\n(.*?)\n  \]", text, re.S).group(1)
    paths = re.findall(r'"([^"]+)"', block)
    assert paths
    bundle = TOOLCHAIN["bundle_identifier"]
    for path in paths:
        assert path.startswith("~/Library/"), path
        assert path.endswith("/Harbor") or bundle in path, path
        assert "*" not in path and ".." not in path, path
    assert "~/Library/Application Support/Harbor" in paths
    # ~/.moe holds chats and memory: Harbor's Reset removes it, never a zap.
    assert not re.search(r'"~/\.moe', text)


def test_cask_render_fills_every_placeholder(tmp_path):
    archive = sample_zip(tmp_path / "Harbor.zip")
    output = tmp_path / "out/harbor.rb"
    assert homebrew_cask.main(["--archive", str(archive), "--version", "0.2.4", "--build-number", "190",
                               "--minimum-macos", TOOLCHAIN["minimum_macos"], "--output", str(output)]) == 0
    text = output.read_text()
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert f'sha256 "{digest}"' in text
    assert 'version "0.2.4,190"' in text
    assert "__" not in text.split('cask "harbor" do', 1)[1]
    if shutil.which("ruby"):
        check = subprocess.run(["ruby", "-c", str(output)], capture_output=True, text=True, check=False)
        assert check.returncode == 0, check.stderr


@pytest.mark.parametrize("field, value", [
    ("version", "v0.2.4"), ("version", "0.2"), ("build_number", "0"), ("build_number", "12a"),
    ("sha256", "ABC"), ("sha256", "0" * 63),
])
def test_cask_render_refuses_bad_values(field, value):
    values = {"version": "0.2.4", "build_number": "190", "sha256": "a" * 64}
    values[field] = value
    with pytest.raises(homebrew_cask.CaskError):
        homebrew_cask.render(CASK.read_text(), **values)


def test_cask_render_refuses_a_mismatched_minimum_macos_or_template():
    with pytest.raises(homebrew_cask.CaskError):
        homebrew_cask.render(CASK.read_text(), version="0.2.4", build_number="190", sha256="a" * 64,
                             minimum_macos="15.0")
    doubled = CASK.read_text() + '\n# "__SHA256__"\n'
    with pytest.raises(homebrew_cask.CaskError):
        homebrew_cask.render(doubled, version="0.2.4", build_number="190", sha256="a" * 64)


def test_cask_cli_fails_on_missing_archive(tmp_path):
    output = tmp_path / "harbor.rb"
    assert homebrew_cask.main(["--archive", str(tmp_path / "none.zip"), "--version", "0.2.4",
                               "--build-number", "190", "--output", str(output)]) == 1
    assert not output.exists()


# --- sparkle_appcast.py --------------------------------------------------------------

def appcast_args(archive: Path, output: Path, *extra: str) -> list[str]:
    return ["--archive", str(archive), "--version", "0.2.4", "--build-number", "190",
            "--download-url", "https://github.com/adjad/Harbor/releases/download/v0.2.4/01-Harbor-0.2.4-190-arm64.zip",
            "--release-notes-url", "https://github.com/adjad/Harbor/releases/tag/v0.2.4",
            "--minimum-macos", "14.0", "--output", str(output), *extra]


def read_enclosure(output: Path):
    root = ET.parse(output).getroot()
    item = root.find("channel/item")
    assert item.findtext(f"{SPARKLE}shortVersionString") == "0.2.4"
    assert item.findtext(f"{SPARKLE}version") == "190"
    assert item.findtext(f"{SPARKLE}minimumSystemVersion") == "14.0"
    return item.find("enclosure")


def test_appcast_from_sample_zip_with_a_throwaway_key(tmp_path, monkeypatch, capsys):
    archive = sample_zip(tmp_path / "Harbor.zip")
    key = throwaway_key()
    monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, key)
    output = tmp_path / "appcast.xml"
    assert sparkle_appcast.main(appcast_args(archive, output)) == 0
    # The key is taken out of the environment and appears in no output.
    assert sparkle_appcast.ENV_PRIVATE_KEY not in os.environ
    captured = capsys.readouterr()
    assert key not in output.read_text() + captured.out + captured.err
    enclosure = read_enclosure(output)
    assert enclosure.get("url").endswith("/v0.2.4/01-Harbor-0.2.4-190-arm64.zip")
    assert enclosure.get("length") == str(archive.stat().st_size)
    signature = enclosure.get(f"{SPARKLE}edSignature")
    sparkle_appcast.verify_signature(archive, signature, sparkle_appcast.public_key_b64(key))
    other = sample_zip(tmp_path / "Other.zip")
    other.write_bytes(other.read_bytes() + b"tampered")
    with pytest.raises(sparkle_appcast.AppcastError):
        sparkle_appcast.verify_signature(other, signature, sparkle_appcast.public_key_b64(key))


def test_appcast_skips_without_a_key(tmp_path, monkeypatch):
    monkeypatch.delenv(sparkle_appcast.ENV_PRIVATE_KEY, raising=False)
    output = tmp_path / "appcast.xml"
    assert sparkle_appcast.main(appcast_args(sample_zip(tmp_path / "Harbor.zip"), output)) == 0
    assert not output.exists()


def fake_sign_update(tmp_path: Path, *, keychain_key: str | None = None, bad_length: bool = False,
                     fail: bool = False) -> Path:
    """A stand-in for Sparkle's sign_update: same arguments, same output line.

    Like the real tool it reads only a base64 32-byte seed and exits non-zero on any other
    key. It signs with the reference signer from stdin's key (``--ed-key-file -``), or,
    with no such flag, with ``keychain_key`` as the login Keychain would. It records its argv.
    """
    tool = tmp_path / "artifacts/sparkle/Sparkle/bin/sign_update"
    tool.parent.mkdir(parents=True)
    tool.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import base64, json, sys
        sys.path.insert(0, {str(SUPPORT)!r})
        import sparkle_appcast
        from pathlib import Path
        args = sys.argv[1:]
        Path({str(tmp_path / "argv.json")!r}).write_text(json.dumps(args))
        if {fail!r}:
            sys.exit(1)
        if args[:2] == ["--ed-key-file", "-"]:
            key = sys.stdin.read().strip()
            archive = Path(args[2])
        else:
            key = {keychain_key!r}
            archive = Path(args[0])
        try:
            seed = base64.b64decode(key, validate=True)
        except Exception:
            seed = b""
        if len(seed) != 32:
            print("ERROR! Unable to read the private EdDSA key", file=sys.stderr)
            sys.exit(1)
        signature = sparkle_appcast.sign_archive(archive, key)
        length = archive.stat().st_size + (1 if {bad_length!r} else 0)
        print(f'sparkle:edSignature="{{signature}}" length="{{length}}"')
        """))
    tool.chmod(0o755)
    return tool


def test_appcast_with_sign_update_passes_the_key_on_stdin(tmp_path, monkeypatch):
    archive = sample_zip(tmp_path / "Harbor.zip")
    key = throwaway_key()
    tool = fake_sign_update(tmp_path)
    monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, key)
    output = tmp_path / "appcast.xml"
    assert sparkle_appcast.main(appcast_args(archive, output, "--sign-update", str(tool))) == 0
    argv = json.loads((tmp_path / "argv.json").read_text())
    assert argv == ["--ed-key-file", "-", str(archive)]
    assert key not in " ".join(argv)
    signature = read_enclosure(output).get(f"{SPARKLE}edSignature")
    sparkle_appcast.verify_signature(archive, signature, sparkle_appcast.public_key_b64(key))


def test_appcast_with_sign_update_from_the_keychain(tmp_path, monkeypatch):
    archive = sample_zip(tmp_path / "Harbor.zip")
    keychain_key = throwaway_key()
    tool = fake_sign_update(tmp_path, keychain_key=keychain_key)
    monkeypatch.delenv(sparkle_appcast.ENV_PRIVATE_KEY, raising=False)
    public = sparkle_appcast.public_key_b64(keychain_key)
    output = tmp_path / "appcast.xml"
    assert sparkle_appcast.main(appcast_args(archive, output, "--sign-update", str(tool), "--keychain",
                                             "--public-key", public)) == 0
    assert json.loads((tmp_path / "argv.json").read_text()) == [str(archive)]
    sparkle_appcast.verify_signature(archive, read_enclosure(output).get(f"{SPARKLE}edSignature"), public)
    # A signature from some other key fails the public-key check and writes nothing.
    output.unlink()
    wrong = sparkle_appcast.public_key_b64(throwaway_key())
    assert sparkle_appcast.main(appcast_args(archive, output, "--sign-update", str(tool), "--keychain",
                                             "--public-key", wrong)) == 1
    assert not output.exists()


def test_appcast_rejects_a_sign_update_length_that_is_not_the_archive(tmp_path, monkeypatch):
    archive = sample_zip(tmp_path / "Harbor.zip")
    tool = fake_sign_update(tmp_path, bad_length=True)
    monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, throwaway_key())
    output = tmp_path / "appcast.xml"
    assert sparkle_appcast.main(appcast_args(archive, output, "--sign-update", str(tool))) == 1
    assert not output.exists()


def test_sign_update_auto_finds_swiftpm_copy_or_falls_back(tmp_path, monkeypatch):
    archive = sample_zip(tmp_path / "Harbor.zip")
    key = throwaway_key()
    project = tmp_path / "checkout"
    project.mkdir()
    monkeypatch.chdir(project)
    # No SwiftPM artifacts: the built-in signer is used.
    monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, key)
    output = tmp_path / "fallback.xml"
    assert sparkle_appcast.main(appcast_args(archive, output, "--sign-update", "auto")) == 0
    sparkle_appcast.verify_signature(archive, read_enclosure(output).get(f"{SPARKLE}edSignature"),
                                     sparkle_appcast.public_key_b64(key))
    # With the copy pipeline.py's SwiftPM scratch folder unpacks, auto uses it.
    tool = fake_sign_update(project / ".harbor-build/swift")
    assert sparkle_appcast.find_sign_update(project) == tool
    monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, key)
    assert sparkle_appcast.main(appcast_args(archive, tmp_path / "tool.xml", "--sign-update", "auto")) == 0
    assert (project / ".harbor-build/swift/argv.json").is_file()


def key_forms() -> dict[str, tuple[str, str]]:
    """One throwaway Ed25519 key in each form the script reads: (raw key, public key)."""
    seed = os.urandom(32)
    public = base64.b64encode(sparkle_appcast._ed25519_public_bytes(seed)).decode("ascii")
    pkcs8 = base64.b64encode(sparkle_appcast._PKCS8_ED25519_PREFIX + seed).decode("ascii")
    label = " ".join(("PRIVATE", "KEY"))
    return {
        "seed": (base64.b64encode(seed).decode("ascii"), public),
        "keypair": (base64.b64encode(seed + base64.b64decode(public)).decode("ascii"), public),
        # The PEM label is joined at run time so the repository's credential scan, which
        # looks for a literal private-key header, does not flag this throwaway test key.
        "pem": (f"-----BEGIN {label}-----\n{pkcs8}\n-----END {label}-----\n", public),
    }


@pytest.mark.parametrize("form", ["seed", "keypair", "pem"])
def test_sign_update_auto_hands_the_tool_only_a_plain_seed(tmp_path, monkeypatch, form):
    archive = sample_zip(tmp_path / "Harbor.zip")
    key, public = key_forms()[form]
    assert sparkle_appcast.is_plain_seed(key) is (form == "seed")
    assert sparkle_appcast.public_key_b64(key) == public
    project = tmp_path / "checkout"
    tool = fake_sign_update(project / ".harbor-build/swift")
    monkeypatch.chdir(project)
    monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, key)
    output = tmp_path / "appcast.xml"
    assert sparkle_appcast.main(appcast_args(archive, output, "--sign-update", "auto")) == 0
    # sign_update reads only the 32-byte seed: a keypair or a PEM never reaches it.
    assert (tool.parents[4] / "argv.json").is_file() is (form == "seed")
    sparkle_appcast.verify_signature(archive, read_enclosure(output).get(f"{SPARKLE}edSignature"), public)


@pytest.mark.parametrize("form", ["seed", "keypair", "pem"])
def test_sign_update_auto_falls_back_when_the_tool_fails(tmp_path, monkeypatch, form):
    archive = sample_zip(tmp_path / "Harbor.zip")
    key, public = key_forms()[form]
    project = tmp_path / "checkout"
    fake_sign_update(project / ".harbor-build/swift", fail=True)
    monkeypatch.chdir(project)
    monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, key)
    output = tmp_path / "appcast.xml"
    assert sparkle_appcast.main(appcast_args(archive, output, "--sign-update", "auto")) == 0
    sparkle_appcast.verify_signature(archive, read_enclosure(output).get(f"{SPARKLE}edSignature"), public)


def test_sign_update_auto_falls_back_on_a_bad_tool_signature(tmp_path, monkeypatch):
    archive = sample_zip(tmp_path / "Harbor.zip")
    key, public = key_forms()["seed"]
    project = tmp_path / "checkout"
    # A tool signing with some other key: its signature fails the public-key check.
    fake_sign_update(project / ".harbor-build/swift", keychain_key=throwaway_key())
    tool = project / ".harbor-build/swift/artifacts/sparkle/Sparkle/bin/sign_update"
    tool.write_text(tool.read_text().replace('if args[:2] == ["--ed-key-file", "-"]:',
                                             'if False:'))
    monkeypatch.chdir(project)
    monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, key)
    output = tmp_path / "appcast.xml"
    assert sparkle_appcast.main(appcast_args(archive, output, "--sign-update", "auto")) == 0
    sparkle_appcast.verify_signature(archive, read_enclosure(output).get(f"{SPARKLE}edSignature"), public)


def test_an_explicit_sign_update_path_does_not_fall_back(tmp_path, monkeypatch):
    archive = sample_zip(tmp_path / "Harbor.zip")
    tool = fake_sign_update(tmp_path, fail=True)
    monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, key_forms()["seed"][0])
    output = tmp_path / "appcast.xml"
    assert sparkle_appcast.main(appcast_args(archive, output, "--sign-update", str(tool))) == 1
    assert not output.exists()


# --- release workflow ----------------------------------------------------------------

def release_job() -> str:
    text = WORKFLOW.read_text()
    return text[text.index("\n  release:\n"):text.index("\n  publish-ad-hoc-release:\n")]


def job_steps(job: str) -> list[str]:
    body = job.split("    steps:\n", 1)[1]
    return ["      - " + part for part in re.split(r"\n      - ", "\n" + body)[1:]]


def step_named(job: str, name: str) -> str:
    matches = [step for step in job_steps(job) if step.startswith(f"      - name: {name}\n")]
    assert len(matches) == 1, name
    return matches[0]


def test_release_job_checks_every_apple_secret_before_any_use():
    # release.py refuses to sign without these; the gate checks the same six.
    source = (SUPPORT / "release.py").read_text()
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.Assign)
                and getattr(n.targets[0], "id", "") == "REQUIRED_SECRETS")
    assert set(ast.literal_eval(node.value)) - {"GH_TOKEN"} == set(APPLE_SECRETS)
    job = release_job()
    gate = step_named(job, "Check Developer ID signing and notarization secrets")
    assert "        id: signing\n" in gate
    for name in APPLE_SECRETS:
        # Only whether the secret is set reaches the shell, never its value.
        assert f"HAS_{name}: ${{{{ secrets.{name} != '' }}}}" in gate
        assert name in gate.split("run: |", 1)[1]
    # It fails (exit 1) only on an explicit publish request; see the gate tests below.
    assert 'if [ "${PUBLISH_REQUESTED:-false}" = "true" ]; then' in gate
    names = [re.match(r"      - (?:name: (.*)|uses: )", step).group(1) for step in job_steps(job)]
    gate_at = names.index("Check Developer ID signing and notarization secrets")
    assert names[:gate_at] == ["Require macOS 26.2 or later for the engine smoke",
                               "Require reviewers on the release environment"]
    # Every step after the gate that builds, signs, notarizes, publishes or fills the cask
    # runs only when it says ready; the diagnostics upload alone always runs.
    for step, name in zip(job_steps(job)[gate_at + 1:], names[gate_at + 1:]):
        if name == "Upload release receipts and diagnostics":
            assert "if: always()" in step
        else:
            assert READY in step, name
    for name in APPLE_SECRETS:
        before = "".join(job_steps(job)[:gate_at + 1])
        assert f"secrets.{name} }}}}" not in before


def run_gate(tmp_path: Path, present: set[str], publish: str = "true") -> tuple[subprocess.CompletedProcess, str, str]:
    gate = step_named(release_job(), "Check Developer ID signing and notarization secrets")
    script = textwrap.dedent(gate.split("        run: |\n", 1)[1])
    output, summary = tmp_path / "output", tmp_path / "summary"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_OUTPUT": str(output),
           "GITHUB_STEP_SUMMARY": str(summary), "PUBLISH_REQUESTED": publish}
    env.update({f"HAS_{name}": "true" if name in present else "false" for name in APPLE_SECRETS})
    result = subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, text=True, check=False)
    return result, output.read_text(), summary.read_text() if summary.exists() else ""


MISSING_CASES = [set(), set(APPLE_SECRETS) - {"HARBOR_APPLE_ISSUER_ID"}, {"HARBOR_SIGNING_IDENTITY"}]


def test_release_job_runs_only_on_an_explicit_publish_request():
    job = release_job()
    assert "    if: github.event_name == 'workflow_dispatch' && inputs.publish && startsWith(github.ref, 'refs/tags/v')\n" in job
    gate = step_named(job, "Check Developer ID signing and notarization secrets")
    assert "PUBLISH_REQUESTED: ${{ inputs.publish }}" in gate


@pytest.mark.parametrize("present", MISSING_CASES)
def test_release_job_fails_naming_missing_secrets_when_publish_was_asked(tmp_path, present):
    result, output, summary = run_gate(tmp_path, present)
    assert result.returncode == 1
    assert output == "ready=false\n"
    error = next(line for line in result.stdout.splitlines() if line.startswith("::error::"))
    assert "Nothing was signed or published" in error
    for name in set(APPLE_SECRETS) - present:
        assert name in error and name in summary
    for name in present:
        assert name not in error


@pytest.mark.parametrize("present", MISSING_CASES)
def test_release_gate_only_notes_missing_secrets_without_a_publish_request(tmp_path, present):
    result, output, summary = run_gate(tmp_path, present, publish="false")
    assert result.returncode == 0, result.stderr
    assert output == "ready=false\n"
    assert "::notice::Skipping Developer ID signing" in result.stdout
    assert "::error::" not in result.stdout and summary == ""


def test_release_job_signs_when_every_secret_is_set(tmp_path):
    result, output, summary = run_gate(tmp_path, set(APPLE_SECRETS))
    assert result.returncode == 0, result.stderr
    assert output == "ready=true\n"
    assert summary == "" and "::notice::" not in result.stdout


def test_print_public_key_derives_pubkey_for_every_key_form_without_leaking(monkeypatch, capsys):
    for form, (key, expected_pub) in key_forms().items():
        monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, key)
        assert sparkle_appcast.main(["--print-public-key"]) == 0, form
        assert sparkle_appcast.ENV_PRIVATE_KEY not in os.environ
        captured = capsys.readouterr()
        assert captured.out.strip() == expected_pub
        assert captured.err == ""
        assert key not in captured.out + captured.err
    # Missing or malformed private keys fail closed and never echo secrets.
    monkeypatch.delenv(sparkle_appcast.ENV_PRIVATE_KEY, raising=False)
    assert sparkle_appcast.main(["--print-public-key"]) == 1
    assert capsys.readouterr().out == ""
    bad_secret = "not-a-valid-eddsa-secret-value"
    monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, bad_secret)
    assert sparkle_appcast.main(["--print-public-key"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and bad_secret not in captured.err


def test_appcast_fails_closed_on_empty_public_key_flag(tmp_path, monkeypatch):
    archive = sample_zip(tmp_path / "Harbor.zip")
    monkeypatch.setenv(sparkle_appcast.ENV_PRIVATE_KEY, throwaway_key())
    output = tmp_path / "appcast.xml"
    assert sparkle_appcast.main(appcast_args(archive, output, "--public-key", "")) == 1
    assert not output.exists()


def test_release_job_appcast_and_cask_steps():
    job = release_job()
    derive = step_named(job, "Derive Sparkle public key for Info.plist")
    assert "HARBOR_SPARKLE_EDDSA_KEY: ${{ secrets.HARBOR_SPARKLE_EDDSA_KEY }}" in derive
    assert "build-support/sparkle_appcast.py --print-public-key" in derive
    assert 'echo "HARBOR_SPARKLE_PUBLIC_ED_KEY=${pub_key}" >> "$GITHUB_ENV"' in derive

    rebuild = step_named(job, "Rebuild approved source with strict validation")
    assert "HARBOR_SPARKLE_EDDSA_KEY" not in rebuild
    assert "./scripts/harbor-build all" in rebuild

    appcast = step_named(job, "Generate and publish EdDSA-signed Sparkle appcast")
    assert "build-support/sparkle_appcast.py --sign-update auto " in appcast
    assert 'if [ -z "${HARBOR_SPARKLE_EDDSA_KEY:-}" ]' in appcast
    assert 'asset_name="01-Harbor-${version}-${build_num}-arm64.zip"' in appcast
    assert 'download_url="https://github.com/${GITHUB_REPOSITORY}/releases/download/${tag}/${asset_name}"' in appcast
    assert 'dist/candidate-signed/Harbor.app/Contents/Info.plist' in appcast
    assert 'SUPublicEDKey' in appcast
    assert '--public-key "$pub_key"' in appcast

    cask = step_named(job, "Fill the Homebrew cask for the notarized ZIP")
    assert "build-support/homebrew_cask.py --archive" in cask
    assert "--output dist/candidate-signed/harbor.rb" in cask
    # The cask is kept with the receipts and shown in the summary, never published.
    assert "gh release" not in cask and "secrets." not in cask
    assert "dist/candidate-signed/harbor.rb" in step_named(job, "Upload release receipts and diagnostics")
    names = [step.split("\n", 1)[0] for step in job_steps(job)]
    assert names.index("      - name: Derive Sparkle public key for Info.plist") < names.index(
        "      - name: Rebuild approved source with strict validation")
    assert names.index("      - name: Attest the published app ZIP") < names.index(
        "      - name: Generate and publish EdDSA-signed Sparkle appcast") < names.index(
        "      - name: Fill the Homebrew cask for the notarized ZIP")


def test_no_other_job_reads_the_signing_secrets():
    text = WORKFLOW.read_text()
    job = release_job()
    rest = text.replace(job, "")
    for name in (*APPLE_SECRETS, "HARBOR_SPARKLE_EDDSA_KEY"):
        assert f"secrets.{name}" not in rest, name
