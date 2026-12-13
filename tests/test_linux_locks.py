"""The Linux dependency locks keep the macOS pins and leave out Apple-only packages."""
from __future__ import annotations

from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1]
SUPPORT = ROOT / "build-support"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)", re.MULTILINE)
APPLE_ONLY = {"laya-coreml", "coremltools"}
# The Linux keyring and encrypted password file (service/linux/secrets.py), where a Mac uses
# Keychain, the time zones zoneinfo reads, where a Mac has its own, speech (service/linux/voice),
# where a Mac has Apple's frameworks, phone numbers in texts (service/providers/messages), and
# QR codes (segno).
LINUX_ONLY = {"secretstorage", "jeepney", "cryptography", "tzdata", "phonenumbers", "segno", "sherpa-onnx"}
PAIRS = [("requirements-linux-runtime.lock", "requirements-runtime.lock"),
         ("requirements-linux-test.lock", "requirements-test.lock")]


def _name(raw: str) -> str:
    return re.sub(r"[-_.]+", "-", raw).lower()


def pins(path: Path) -> dict[str, str]:
    return {_name(name): version for name, version in PIN.findall(path.read_text(encoding="utf-8"))}


@pytest.mark.parametrize("linux,mac", PAIRS)
def test_every_shared_package_has_the_macos_version(linux, mac):
    linux_pins, mac_pins = pins(SUPPORT / linux), pins(SUPPORT / mac)
    shared = linux_pins.keys() & mac_pins.keys()
    assert len(shared) >= 25, "the locks should share the whole web and document stack"
    assert {name: (linux_pins[name], mac_pins[name])
            for name in shared if linux_pins[name] != mac_pins[name]} == {}


@pytest.mark.parametrize("linux,mac", PAIRS)
def test_linux_locks_have_no_apple_only_packages(linux, mac):
    assert not APPLE_ONLY & pins(SUPPORT / linux).keys()
    assert APPLE_ONLY <= pins(SUPPORT / mac).keys(), "the macOS lock still carries them"


@pytest.mark.parametrize("linux,_mac", PAIRS)
def test_linux_locks_are_hash_pinned_registry_requirements(linux, _mac):
    text = (SUPPORT / linux).read_text(encoding="utf-8")
    requirements = re.split(r"\n(?=[A-Za-z0-9])", text.strip())
    assert requirements and all(PIN.match(block) and "--hash=sha256:" in block for block in requirements)
    assert "--index-url" not in text and " @ " not in text


@pytest.mark.parametrize("source,direct", [
    ("requirements-linux-runtime.in", ROOT / "requirements-runtime.txt"),
    ("requirements-linux-test.in", SUPPORT / "requirements-test.in")])
def test_linux_inputs_are_the_macos_inputs_without_laya(source, direct):
    linux, mac = pins(SUPPORT / source), pins(direct)
    assert ({name: version for name, version in linux.items() if name not in LINUX_ONLY}
            == {name: version for name, version in mac.items() if name not in APPLE_ONLY})


@pytest.mark.parametrize("linux,mac", PAIRS)
def test_linux_only_packages_are_pinned_on_linux_and_absent_on_macos(linux, mac):
    assert LINUX_ONLY <= pins(SUPPORT / linux).keys()
    assert not LINUX_ONLY & pins(SUPPORT / mac).keys()
