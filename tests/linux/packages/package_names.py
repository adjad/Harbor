"""Run in a distribution's container: does it have every package `harbor doctor` names?

    python3 package_names.py <folder holding harbor_doctor>
"""
import subprocess
import sys

sys.path.insert(0, sys.argv[1])
from harbor_doctor import distro

QUERY = {"debian": ["apt-cache", "show"], "fedora": ["dnf", "-q", "repoquery", "--whatprovides"],
         "suse": ["zypper", "--non-interactive", "--quiet", "search", "--match-exact", "--provides"],
         "arch": ["pacman", "-Si"]}
# Not in every release of a family; doctor still names them where they are.
KNOWN_ABSENT = {("debian", "gir1.2-gtk4layershell-1.0")}

here = distro.detect()
absent = []
for name in (name for names in distro.PACKAGES.values()
             for name in names[distro.FAMILIES.index(here.family)].split()):
    if name in [item for item, _ in absent]:
        continue
    done = subprocess.run([*QUERY[here.family], name], capture_output=True, text=True)
    if done.returncode or not done.stdout.strip():
        absent.append((name, (here.family, name) in KNOWN_ABSENT))
for name, known in absent:
    print(f"{here.name} has no package {name}{' (known)' if known else ''}")
sys.exit(any(not known for _, known in absent))
