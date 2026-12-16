#!/bin/bash
# The sandbox's live check on a distribution with a newer systemd than the CI machine's, as an
# ordinary person with a systemd of their own. For CI (linux-security.yml):
#   newer_systemd.sh archlinux:latest|fedora:latest PYTHON_FOLDER form...
# The container boots systemd and uses this machine's kernel. PYTHON_FOLDER is the Python with
# the test packages; it and this checkout are only read.
set -euo pipefail
image=$1 python=$2; shift 2
repo=$(cd "$(dirname "$0")/../.." && pwd)
name=harbor-newer-systemd
case $image in
    archlinux*) install="pacman -Syu --noconfirm --needed systemd bubblewrap git curl glib2 gcc python sudo util-linux" ;;
    fedora*) install="dnf install -y systemd bubblewrap git curl glib2 gcc python3 sudo util-linux findutils procps-ng bzip2-libs sqlite-libs" ;;
    *) echo "no install line for $image" >&2; exit 2 ;;
esac
docker build -t "$name" - <<DOCKER
FROM $image
RUN $install
RUN useradd --create-home --uid 1234 tester && usermod -aG systemd-journal tester \\
    && mkdir -p /var/lib/systemd/linger && touch /var/lib/systemd/linger/tester
DOCKER
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" --privileged --cgroupns=private --tmpfs /run --stop-signal=SIGRTMIN+3 \
    -v "$repo:$repo:ro" -v "$python:$python:ro" "$name" /usr/lib/systemd/systemd >/dev/null
for _ in $(seq 60); do
    if docker exec "$name" test -S /run/user/1234/bus; then break; fi
    sleep 1
done
docker exec "$name" test -S /run/user/1234/bus || { docker exec "$name" journalctl --no-pager -n 80; exit 1; }
failed=0
for form in "$@"; do
    echo "== $image, $form"
    docker exec -u tester -w /home/tester -e HOME=/home/tester -e RUNNER_TEMP=/home/tester -e LANG=C.UTF-8 -e PYTHONDONTWRITEBYTECODE=1 \
        -e XDG_RUNTIME_DIR=/run/user/1234 -e DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1234/bus \
        -e HARBOR_NEEDS_SYSTEMD=258 \
        "$name" "$python/bin/python" "$repo/linux/jail/jail_live_check.py" "$form" || failed=1
done
exit "$failed"
