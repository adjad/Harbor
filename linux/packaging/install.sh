#!/bin/sh
# Install Harbor for this user only. No root needed.
#   ./install.sh              install, or update an installed copy
#   ./install.sh --uninstall  remove it (your data in ~/.moe is left alone)
# Harbor is copied to ~/.local/share/harbor/versions/<version> and `current` points at the
# copy in use, so this folder can be deleted afterwards. The version before is kept.
set -eu

app=com.harbor.assistant
root=$(dirname -- "$(readlink -f -- "$0")")
bin_dir="$HOME/.local/bin"
data_dir="${XDG_DATA_HOME:-$HOME/.local/share}"
store="$data_dir/harbor"
versions="$store/versions"
current="$store/current"
link="$bin_dir/harbor"
desktop="$data_dir/applications/$app.desktop"
bus_service="$data_dir/dbus-1/services/$app.service"
extension=harbor@adjad.github.io
old_desktop="$data_dir/applications/harbor.desktop"
icons="$data_dir/icons/hicolor"
mime_cache="$data_dir/applications/mimeinfo.cache"
# Says that update-desktop-database made $mime_cache during an install, so that --uninstall may
# take it away again. A cache that was there before belongs to the desktop and stays.
mime_mark="$store/made-mimeinfo-cache"

say() { printf '%s\n' "$*"; }
fail() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

# Succeeds when the link at $1 belongs to a Harbor package: it resolves to <pkg>/bin/harbor
# with the shell package beside it, or it is dangling (an old package was deleted) and its
# text names bin/harbor in a folder whose name starts with harbor-linux-, or this
# installer's own `current`. Someone else's program called harbor fails.
is_harbor_link() {
    candidate=$1
    [ -L "$candidate" ] || return 1
    target=$(readlink -- "$candidate" || true)
    resolved=$(readlink -f -- "$candidate" 2>/dev/null || true)
    case "$resolved" in
        */bin/harbor)
            pkg=$(dirname -- "$(dirname -- "$resolved")")
            [ -d "$pkg/lib/harbor/shell/harbor_shell" ] && return 0 ;;
    esac
    if [ ! -e "$candidate" ]; then
        [ "$target" = "$current/bin/harbor" ] && return 0
        case "$target" in
            */harbor-linux-*/bin/harbor | harbor-linux-*/bin/harbor) return 0 ;;
        esac
    fi
    return 1
}

is_our_desktop() { [ -f "$1" ] && [ ! -L "$1" ] && grep -q '^X-Harbor-Linux=true$' "$1"; }

# The file the card writes to start at login names the harbor command it starts. The package for
# everyone has the same file in the same place, so it is ours only when that command is.
is_our_autostart() {
    [ -f "$1" ] && [ ! -L "$1" ] || return 1
    command=$(sed -n 's/^Exec="\{0,1\}\(.*harbor\)"\{0,1\} window --hidden$/\1/p' "$1" | head -n 1)
    case "$command" in
        "$store"/*) return 0 ;;
        "$link") { [ ! -e "$link" ] && [ ! -L "$link" ]; } || is_harbor_link "$link" ;;
        # Written while the command was not on the PATH: ours when no other harbor answers to it.
        harbor) found=$(command -v harbor || true); [ -z "$found" ] || { [ "$found" = "$link" ] && is_harbor_link "$link"; } ;;
        *) return 1 ;;
    esac
}

# A version folder is one this script made: it holds Harbor's own build record.
is_version_dir() { [ -d "$1" ] && [ ! -L "$1" ] && [ -f "$1/lib/harbor/build-info.json" ]; }

# One install or removal at a time; a second one waits. The lock is on the folder itself, so no
# file is left behind, and it ends with this script however that ends.
lock() {
    command -v flock >/dev/null 2>&1 || fail "the program flock is missing; install util-linux"
    exec 9< "$data_dir"
    code=0
    flock -w 300 9 || code=$?
    case "$code" in
        0) ;;
        1) fail "another install or removal of Harbor is still running; try again when it is done" ;;
        *) say "Could not lock $data_dir, as on some network folders. Run only one install or removal of Harbor at a time: two at once can delete the version the other just put in, and the harbor command then finds nothing until you install again. Your data in ~/.moe is not affected." >&2 ;;
    esac
}

version_name() {
    printf '%s-%s' "$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$1/lib/harbor/build-info.json")" \
        "$(sed -n 's/.*"commit": *"\([0-9a-f]\{8\}\).*/\1/p' "$1/lib/harbor/build-info.json")"
}

# What a stopped install left: .partial-<its process> is an unfinished copy, .replaced-<its
# process> the version it was about to replace, which goes back if nothing took its place.
# With "all" both go. An install that is still running is left alone.
clear_leftovers() {
    for left in "$versions"/.partial-* "$versions"/.replaced-*; do
        if [ ! -d "$left" ] || [ -L "$left" ]; then continue; fi
        if [ "${left##*-}" != $$ ] && kill -0 "${left##*-}" 2>/dev/null; then continue; fi
        case "$left" in
            */.replaced-*)
                if [ "${1:-}" != all ] && is_version_dir "$left" && [ ! -e "$versions/$(version_name "$left")" ]; then
                    mv -- "$left" "$versions/$(version_name "$left")"
                    continue
                fi ;;
        esac
        rm -rf -- "$left"
    done
}

refresh_menu() {
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$data_dir/applications" 2>/dev/null || true
}

refresh_icons() {
    # Only a cache that is already there: without one the folder itself is read, and a new one
    # would stay behind after --uninstall.
    [ -f "$icons/icon-theme.cache" ] || return 0
    command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t -f "$icons" 2>/dev/null || true
}

# Whether any menu entry besides those removed is left in the folder, or in a folder in it (Wine
# puts its entries in applications/wine/): the cache covers those too.
other_menu_entries() {
    [ -d "$data_dir/applications" ] || return 1
    [ -n "$(find "$data_dir/applications" -name '*.desktop' -print 2>/dev/null | head -n 1)" ]
}

# GNOME's copy of Harbor's extension, where the shell put it. The shell turns it off in GNOME's
# lists and deletes the copy; where the installed shell cannot run, the copy is deleted here (a
# link someone made themself goes, but not what it points at).
remove_extension() {
    copy="$HOME/.local/share/gnome-shell/extensions/$extension"
    [ -e "$copy" ] || [ -L "$copy" ] || return 0
    shell="$current/lib/harbor/shell"
    python=/usr/bin/python3
    [ -x "$python" ] || python=$(command -v python3 || true)
    if [ -n "$python" ] && [ -f "$shell/harbor_shell/surface/gnome.py" ]; then
        if why=$(unset PYTHONHOME PYTHONSTARTUP; "$python" -I -c 'import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module("harbor_shell.surface.gnome", run_name="__main__", alter_sys=True)' "$shell" --remove 2>&1); then
            say "Removed Harbor's GNOME extension"
            return 0
        fi
        say "$why" >&2
        return 0
    fi
    if [ -L "$copy" ]; then rm -f -- "$copy"; else rm -rf -- "$copy"; fi
    say "Removed $copy"
}

uninstall() {
    if [ -d "$data_dir" ]; then lock; fi
    autostart="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/$app.desktop"
    if is_our_autostart "$autostart"; then
        rm -f -- "$autostart"
        say "Removed $autostart"
    fi
    if [ -L "$link" ]; then
        if is_harbor_link "$link"; then
            rm -f -- "$link"
            say "Removed $link"
        else
            say "Left $link alone: it does not point at a Harbor package" >&2
        fi
    fi
    for entry in "$desktop" "$old_desktop"; do
        if is_our_desktop "$entry"; then
            rm -f -- "$entry"
            say "Removed $entry"
        fi
    done
    if [ -f "$bus_service" ] && grep -qF "$current/bin/harbor" "$bus_service"; then rm -f -- "$bus_service"; fi
    for icon in "$icons"/*/apps/"$app".png "$icons"/*/apps/"$app".svg "$icons"/*/apps/"$app"-symbolic.svg; do
        if [ -f "$icon" ]; then rm -f -- "$icon"; fi
    done
    remove_extension
    clear_leftovers all
    for version in "$versions"/*; do
        if is_version_dir "$version"; then
            rm -rf -- "$version"
            say "Removed $version"
        fi
    done
    if [ -L "$current" ]; then rm -f -- "$current"; fi
    made_cache=no
    if [ -f "$mime_mark" ]; then made_cache=yes; rm -f -- "$mime_mark"; fi
    rmdir -- "$versions" "$store" 2>/dev/null || true
    # The cache an install made goes when nothing else in the folder needs it; otherwise it is
    # made again without Harbor's entry. Where there is none, none is made.
    if [ "$made_cache" = yes ] && ! other_menu_entries; then
        rm -f -- "$mime_cache"
    elif [ -f "$mime_cache" ]; then
        refresh_menu
    fi
    refresh_icons
    say "Harbor is uninstalled. Your data was not touched. To remove it too, delete what is there of:"
    say "  $HOME/.moe"
    say "  $HOME/.moe.harbor-lock (empty; it lets one Harbor at a time use that data)"
    for folder in "${XDG_CONFIG_HOME:-$HOME/.config}/harbor" "${XDG_STATE_HOME:-$HOME/.local/state}/harbor" "$store"; do
        if [ -d "$folder" ]; then say "  $folder"; fi
    done
    for folder in "$data_dir" "$HOME/.local/share"; do
        if [ -d "$folder/gnome-shell/extensions/$extension" ]; then
            say "Harbor's GNOME extension is still there. To remove it: gnome-extensions uninstall $extension"
            break
        fi
    done
}

case "${1:-}" in
    --uninstall | "") ;;
    *) printf 'usage: %s [--uninstall]\n' "$0" >&2; exit 2 ;;
esac
[ "$(id -u)" != 0 ] || fail "run this as yourself, not as root: it installs and removes Harbor for one person. The .deb, .rpm and Arch packages are for everyone, and your package manager removes them"
if [ "${1:-}" = --uninstall ]; then uninstall; exit 0; fi

[ -x "$root/bin/harbor" ] || fail "$root/bin/harbor is missing; run this from the unpacked Harbor folder"
[ -f "$root/lib/harbor/build-info.json" ] || fail "$root/lib/harbor/build-info.json is missing; unpack the archive again"
machine=$(sed -n 's/.*"arch": *"\([^"]*\)".*/\1/p' "$root/lib/harbor/build-info.json")
case "$(uname -s)-$(uname -m)" in
    "Linux-$machine") ;;
    Linux-*) fail "this is the $machine build, and this computer is $(uname -m); download the $(uname -m) one" ;;
esac
# The menu entry quotes the path, and sed writes it in; these characters would need
# escaping in one or the other, so refuse them.
case "$store" in
    *'"'* | *'`'* | *'$'* | *'\'* | *'%'* | *'|'* | *'&'*)
        fail "the folder $store has one of these in its path: \" \` \$ \\ % | &. Set XDG_DATA_HOME to another folder" ;;
esac

mkdir -p -- "$data_dir"
lock

# Everything that could refuse is checked before anything changes.
if [ -e "$link" ] && [ ! -L "$link" ]; then
    fail "$link exists and is not a link; leaving it alone. Move it aside and run this again"
fi
if [ -L "$link" ] && ! is_harbor_link "$link"; then
    fail "$link points at $(readlink -- "$link" || true), which is not a Harbor package; leaving it alone. If it is an old Harbor link, remove it and run this again"
fi
if { [ -e "$desktop" ] || [ -L "$desktop" ]; } && ! is_our_desktop "$desktop"; then
    fail "$desktop is another program's menu entry; leaving it alone. Move it aside and run this again"
fi
if [ -e "$current" ] && [ ! -L "$current" ]; then
    fail "$current exists and is not a link; leaving it alone. Move it aside and run this again"
fi

name=$(version_name "$root")
case "$name" in
    *[!A-Za-z0-9._+-]* | .* | -*) fail "the version in build-info.json is not usable: $name" ;;
esac
mkdir -p -- "$bin_dir" "$data_dir/applications" "$data_dir/dbus-1/services" "$versions"
# Harbor's folder also holds the encrypted password file (secrets.v1). A desktop login's umask
# (0002 on Ubuntu) would leave it open to the person's group, so it is closed to everyone else
# here, on every install. ~/.local/bin and the shared folders beside it keep their mode.
if [ -L "$store" ]; then
    say "$store is a link, so its access is left as it is; make sure only you can open it" >&2
else
    chmod -- 700 "$store"
fi
place="$versions/$name"
clear_leftovers
if [ "$root" != "$(readlink -f -- "$place" 2>/dev/null || true)" ]; then
    # Copied beside its place and moved in whole, so a stopped copy is never used.
    partial="$versions/.partial-$$"
    replaced="$versions/.replaced-$$"
    # However this ends, the version that was there is there again unless the new one is.
    trap 'rm -rf -- "$partial"
        if [ -d "$replaced" ]; then
            if [ -e "$place" ]; then rm -rf -- "$replaced"; else mv -- "$replaced" "$place"; fi
        fi' EXIT
    trap 'exit 130' INT TERM HUP
    say "Copying Harbor to $place"
    mkdir -- "$partial"
    cp -R -p -- "$root/." "$partial/"
    if is_version_dir "$place"; then
        mv -- "$place" "$replaced"
        mv -- "$partial" "$place" || fail "could not put the new copy at $place; the one before is back"
        rm -rf -- "$replaced"
    else
        [ ! -e "$place" ] || fail "$place exists and is not a Harbor version; move it aside"
        mv -- "$partial" "$place"
    fi
fi

before=$(readlink -- "$current" 2>/dev/null || true)
ln -sfn -- "versions/$name" "$current"
ln -sfn -- "$current/bin/harbor" "$link"
say "Installed the harbor command: $link"

tmp="$desktop.tmp.$$"
sed -e "s|@EXEC@|\"$current/bin/harbor\"|" "$root/share/applications/$app.desktop" > "$tmp"
mv -f -- "$tmp" "$desktop"
if is_our_desktop "$old_desktop"; then rm -f -- "$old_desktop"; fi
sed -e "s|@EXEC@|\"$current/bin/harbor\"|" "$root/share/dbus-1/services/$app.service" > "$bus_service.tmp.$$"
mv -f -- "$bus_service.tmp.$$" "$bus_service"
if [ -d "$root/share/icons/hicolor" ]; then
    mkdir -p -- "$icons"
    cp -R -- "$root/share/icons/hicolor/." "$icons/"
fi
if [ -e "$mime_cache" ] || [ -L "$mime_cache" ]; then had_cache=yes; else had_cache=no; fi
refresh_menu
if [ "$had_cache" = no ] && [ -f "$mime_cache" ]; then : > "$mime_mark"; fi
refresh_icons
say "Added Harbor to the applications menu"

# The version used before this one stays, to go back to; older ones go. Installing the version in
# use once more, or after `current` was lost, does not say which came before, so then all stay.
if [ -n "$before" ] && [ "$before" != "versions/$name" ] && is_version_dir "$store/$before"; then
    for version in "$versions"/*; do
        if is_version_dir "$version" && [ "$version" != "$place" ] && [ "versions/${version##*/}" != "$before" ]; then
            rm -rf -- "$version"
        fi
    done
fi

exec 9<&-       # done: nothing started from here on may hold the lock
say ""
# What this computer still needs, with the command that adds it.
"$link" doctor --brief || true
case ":$PATH:" in
    *":$bin_dir:"*) say "Open Harbor from the applications menu, or run: harbor" ;;
    *) say "Open Harbor from the applications menu, or run: $link"
       say "($bin_dir is not on your PATH yet; on most systems it is after you log in again.)" ;;
esac
