"""No Linux doc may say a package installs an AppArmor profile while none does (issue 172, item 2).

`SHIP_APPARMOR_PROFILE` in linux/packaging/build_packages.py decides whether the .deb carries one.
While it is False, a passage that says the .deb installs, ships or carries the profile, or points to
"the AppArmor profile from the .deb", must also say what was built ("As built", "no package", or the
flag's name). The plan's own words may stay, marked as the plan.
"""
from __future__ import annotations

from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "linux" / "packaging"))
import build_packages as packages  # noqa: E402

DOCS = sorted((ROOT / "docs" / "linux").rglob("*.md")) + [ROOT / "linux" / "README.md"]

CLAIM = re.compile(
    r"\.deb`?\s+(installs|ships|carries)\b"          # "the `.deb` installs that profile"
    r"|AppArmor profile\s+from the `?\.deb"           # "the AppArmor profile from the `.deb`"
    r"|packages?\s+(installs|ships|carries)\s+(an?|the|its)\s+AppArmor",
    re.IGNORECASE)
CORRECTED = re.compile(r"as built|no package|SHIP_APPARMOR_PROFILE", re.IGNORECASE)
ITEM = re.compile(r"^\s*(?:[-*] |\d+\. |\|)")


def _passages(text: str):
    """Paragraphs, with each list item and table row as a passage of its own."""
    for paragraph in re.split(r"\n\s*\n", text):
        current: list[str] = []
        for line in paragraph.splitlines():
            if ITEM.match(line) and current:
                yield "\n".join(current)
                current = []
            current.append(line)
        if current:
            yield "\n".join(current)


def stale_claims(text: str) -> list[str]:
    return [p for p in _passages(text)
            if "apparmor" in p.lower() and CLAIM.search(p) and not CORRECTED.search(p)]


def test_the_flag_is_still_off():
    # When a package does carry the profile, this file's rule no longer applies; delete it then.
    assert packages.SHIP_APPARMOR_PROFILE is False


def test_no_linux_doc_says_a_package_installs_the_profile():
    found = {str(doc.relative_to(ROOT)): stale_claims(doc.read_text(encoding="utf-8"))
             for doc in DOCS if doc.is_file()}
    assert {name: claims for name, claims in found.items() if claims} == {}


def test_the_rule_catches_each_way_the_claim_was_written():
    for stale in (
            "- AppArmor decides per executable.\n  The `.deb` installs that profile; the archive cannot.",
            "the fix for this distro (install `bubblewrap`; the Ubuntu AppArmor profile\n  from the `.deb`).",
            "Ubuntu restricts user namespaces. The `.deb` ships an AppArmor profile for `bwrap`.",
            "The package installs an AppArmor profile for harbor-jail."):
        assert stale_claims(stale), stale
    for fine in (
            "The `.deb` installs that AppArmor profile. **As built:** no package carries it yet.",
            "No package installs an AppArmor profile for `bwrap` or `harbor-jail` yet.",
            "AppArmor: the `.deb` installs it (`SHIP_APPARMOR_PROFILE = False` for now).",
            "The `.deb` installs the desktop file.\n\nAppArmor restricts user namespaces."):
        assert not stale_claims(fine), fine
