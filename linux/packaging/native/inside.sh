#!/bin/sh
# Runs as root in the pinned container, for build_native.py. Nothing here is installed on the
# machine that runs the container.
#   inside.sh fetch   copies from Ubuntu's archive, as it was on the day SNAPSHOT names, what the
#                     build needs into /mirror: each suite's signed InRelease, its package lists
#                     and the packages themselves. The only step that uses the network.
#                     /ca.crt is the host's web certificates.
#   inside.sh build   runs with no network at all. apt reads /mirror (read-only) as an archive:
#                     it checks each InRelease against the container's own Ubuntu keys, each list
#                     against the checksums in that InRelease and each package against the
#                     checksum in its list, so the compiler and every header are the ones that
#                     day held, whether /mirror was fetched just now or kept from an earlier run.
#                     /repo is this repository, /source.tar.gz gtk4-layer-shell (its SHA-256
#                     checked already), and /out is what is built.
set -eu
umask 022
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8 SOURCE_DATE_EPOCH=0
SUITES="noble noble-updates noble-security"
COMPONENTS="main universe"
PACKAGES="gcc make meson ninja-build pkg-config libgtk-4-dev libwayland-dev wayland-protocols
    gobject-introspection libgirepository1.0-dev"
KEYS=/usr/share/keyrings/ubuntu-archive-keyring.gpg

sources() {     # sources <archive> [option...]: the same suites, components and keys either way
    rm -f /etc/apt/sources.list.d/*
    for suite in $SUITES; do
        echo "deb [signed-by=$KEYS${2:+ $2}] $1 $suite $COMPONENTS"
    done > /etc/apt/sources.list
}

tries() {       # tries <seconds> <command...>: three tries, each stopped after <seconds>
    limit=$1; shift
    for try in 1 2 3; do
        timeout -k 10 "$limit" "$@" && return 0
        echo "inside.sh: try $try of 3 failed or took over $limit seconds: $*" >&2
        [ "$try" = 3 ] || sleep 15
    done
    return 1
}

case "${1:-}" in
fetch)
    archive="https://snapshot.ubuntu.com/ubuntu/$SNAPSHOT"
    sources "$archive"
    # A stalled answer fails in 30 seconds and is asked again. An answer that only trickles in is
    # stopped by tries, so a fetch gives up in under 17 minutes, inside the job's 20.
    printf '%s\n' 'Acquire::https::CaInfo "/ca.crt";' 'Acquire::Retries "5";' \
        'Acquire::http::Timeout "30";' 'Acquire::https::Timeout "30";' 'Acquire::Languages "none";' \
        > /etc/apt/apt.conf.d/99harbor
    tries 90 apt-get -q update
    # shellcheck disable=SC2086
    apt-get -qq --print-uris install --no-install-recommends $PACKAGES > /tmp/uris
    arch=$(dpkg --print-architecture)
    for suite in $SUITES; do
        mkdir -p "/mirror/dists/$suite"
        # apt keeps InRelease as it came, signature and all.
        cp /var/lib/apt/lists/*_dists_${suite}_InRelease "/mirror/dists/$suite/InRelease"
        # apt keeps its lists recompressed, so each is fetched again as the archive has it, in the
        # .gz form the image's apt asks for, with the SHA-256 InRelease gives.
        for component in $COMPONENTS; do
            name="$component/binary-$arch/Packages.gz"
            sum=$(grep -E "^ [0-9a-f]{64} +[0-9]+ $name\$" "/mirror/dists/$suite/InRelease" | head -n 1 | cut -d ' ' -f 2)
            [ -n "$sum" ] || { echo "$suite InRelease names no $name" >&2; exit 1; }
            echo "$archive/dists/$suite/$name dists/$suite/$name SHA256:$sum"
        done
    done > /tmp/lists
    # Each package's SHA-256, by where the archive keeps it, from the lists apt checked against
    # InRelease. (--print-uris gives only an MD5 sum.)
    for list in /var/lib/apt/lists/*_Packages*; do /usr/lib/apt/apt-helper cat-file "$list"; done \
        | awk '/^Filename: /{f=$2} /^SHA256: /{s=$2} /^$/{if (f && s) print f, s; f=s=""}' > /tmp/sums
    # Each line: 'URL' file size checksum. The package goes where the archive keeps it.
    grep -q "^'" /tmp/uris || { echo "apt named no packages to fetch" >&2; exit 1; }
    grep "^'" /tmp/uris | while read -r url _; do
        url=${url#\'}; url=${url%\'}
        # apt writes ~ : + in a URL as %7e %3a %2b; a package's name has no other such letters.
        path=$(printf '%s\n' "$url" | sed -e "s|^$archive/||" -e 's/%7[eE]/~/g' -e 's/%3[aA]/:/g' -e 's/%2[bB]/+/g')
        case "$path" in
            *%*|*..*|*[!A-Za-z0-9/._+~:-]*) echo "not a package path: $url" >&2; exit 1 ;;
            pool/*.deb) ;;
            *) echo "not in the pool: $url" >&2; exit 1 ;;
        esac
        sum=$(awk -v path="$path" '$1 == path {print $2; exit}' /tmp/sums)
        case "$sum" in
            *[!0-9a-f]*|"") echo "no list names a SHA-256 for $path" >&2; exit 1 ;;
        esac
        [ ${#sum} = 64 ] || { echo "no list names a SHA-256 for $path" >&2; exit 1; }
        echo "$url $path SHA256:$sum"
    done > /tmp/debs
    # Eight at a time: on a bad day the archive takes seconds to answer each one. apt-helper keeps
    # a list or package only when it has the checksum the signed InRelease or list gives, and a
    # kept one is not asked for again on the next try.
    cat > /tmp/get.sh <<'GET'
set -eu
[ -f "/mirror/$2" ] && exit 0
mkdir -p "/mirror/${2%/*}"
/usr/lib/apt/apt-helper -o APT::Sandbox::User=root download-file "$1" "/mirror/$2.part" "$3" > /dev/null
mv "/mirror/$2.part" "/mirror/$2"
GET
    tries 200 sh -c 'cat /tmp/lists /tmp/debs | xargs -n 3 -P 8 sh /tmp/get.sh'
    find /mirror -name '*.part' -exec rm -f {} +
    exit 0 ;;
build) ;;
*) echo "usage: inside.sh fetch|build" >&2; exit 64 ;;
esac

# No by-hash: the mirror keeps each list under its own name. Nothing here says trusted=yes or
# allows an unsigned archive, so a list or package that is not Ubuntu's stops the install.
sources file:/mirror by-hash=no
echo 'Acquire::Languages "none";' > /etc/apt/apt.conf.d/99harbor
apt-get -qq update
# shellcheck disable=SC2086
apt-get -y -qq install --no-install-recommends $PACKAGES > /out/toolchain.log 2>&1 \
    || { tail -40 /out/toolchain.log; exit 1; }
dpkg-query -W -f '${Package} ${Version}\n' > /out/toolchain.txt
rm /out/toolchain.log

work=/build                 # always the same path: some of it can end up in what is built
mkdir -p "$work" /out/files/layer-shell/girepository-1.0 /out/files/licenses
cp -R /repo/linux/wl-helper "$work/wl-helper"
make -C "$work/wl-helper" check OUT="$work/helper"
make -C "$work/wl-helper" OUT="$work/helper"
install -m 755 "$work/helper/harbor-wl-helper" /out/files/harbor-wl-helper

mkdir "$work/source"
tar -xzf /source.tar.gz -C "$work/source" --strip-components 1
meson setup "$work/shell" "$work/source" --prefix /usr --libdir lib --buildtype release -Dvapi=false -Dsmoke-tests=false
meson compile -C "$work/shell"
DESTDIR="$work/installed" meson install -C "$work/shell" > /dev/null
cp -L "$work/installed/usr/lib/libgtk4-layer-shell.so.0" /out/files/layer-shell/
chmod 644 /out/files/layer-shell/libgtk4-layer-shell.so.0
cp "$work/installed/usr/lib/girepository-1.0/Gtk4LayerShell-1.0.typelib" /out/files/layer-shell/girepository-1.0/
strip --strip-unneeded /out/files/harbor-wl-helper /out/files/layer-shell/libgtk4-layer-shell.so.0

# gtk4-layer-shell has some of libwayland's own code in it, without its notice, and both programs
# have Wayland protocols compiled in. wayland-scanner puts each one's notice in the code it writes.
cp "$work/source/LICENSE" /out/files/licenses/gtk4-layer-shell.txt
cp -L /usr/share/doc/libwayland-dev/copyright /out/files/licenses/wayland.txt
find "$work/helper" "$work/shell" -name '*.c' -exec grep -l 'Generated by wayland-scanner' {} + | sort | while read -r code; do
    name=$(basename "$code" .c)
    notice="/out/files/licenses/${name%-protocol}.txt"
    sed -n '/^\/\*$/,/^ \*\/$/p' "$code" | sed -e '/^\/\*$/d' -e '/^ \*\/$/d' -e 's/^ \* \{0,1\}//' > "$notice"
    grep -q Copyright "$notice" || { echo "no notice in $code" >&2; exit 1; }
done
