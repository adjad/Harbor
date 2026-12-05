#!/bin/sh
# Install Harbor for this user only: a `harbor` command in ~/.local/bin and a menu entry.
# The unpacked tree stays where it is and is used in place; move it, then run this again.
#   ./install.sh              install (or refresh) the command and the menu entry
#   ./install.sh --uninstall  remove them (your data in ~/.moe is left alone)
set -eu

root=$(dirname -- "$(readlink -f -- "$0")")
bin_dir="$HOME/.local/bin"
apps_dir="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
link="$bin_dir/harbor"
desktop="$apps_dir/harbor.desktop"

# Succeeds when the link at $1 belongs to a Harbor package: it resolves to <pkg>/bin/harbor
# with the shell package beside it, or it is dangling (an old package was deleted) and its
# text names bin/harbor in a folder whose name starts with harbor-linux-. Someone else's
# program called harbor fails.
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
        case "$target" in
            */harbor-linux-*/bin/harbor | harbor-linux-*/bin/harbor) return 0 ;;
        esac
    fi
    return 1
}

uninstall() {
    if [ -L "$link" ]; then
        # Only a link into a Harbor package: someone else's ~/.local/bin/harbor stays.
        if is_harbor_link "$link"; then
            ours=1
        else
            ours=0
        fi
        if [ "$ours" = 1 ]; then
            rm -f -- "$link"
            echo "Removed $link"
        else
            echo "Left $link alone: it does not point at a Harbor package" >&2
        fi
    fi
    if [ -f "$desktop" ] && grep -q '^X-Harbor-Linux=true$' "$desktop"; then
        rm -f -- "$desktop"
        echo "Removed $desktop"
    fi
}

case "${1:-}" in
    --uninstall) uninstall; exit 0 ;;
    "") ;;
    *) echo "usage: $0 [--uninstall]" >&2; exit 2 ;;
esac

if [ ! -x "$root/bin/harbor" ]; then
    echo "install.sh: $root/bin/harbor is missing; run this from the unpacked Harbor folder" >&2
    exit 1
fi
# The menu entry quotes the path, and sed writes it in; these characters would need
# escaping in one or the other, so refuse them.
case "$root" in
    *'"'* | *'`'* | *'$'* | *'\'* | *'%'* | *'|'* | *'&'*)
        echo "install.sh: move Harbor to a folder whose path has none of these: \" \` \$ \\ % | &" >&2
        exit 1 ;;
esac

mkdir -p -- "$bin_dir" "$apps_dir"
if [ -e "$link" ] && [ ! -L "$link" ]; then
    echo "install.sh: $link exists and is not a link; leaving it alone. Move it aside, or run $root/bin/harbor directly" >&2
    exit 1
fi
if [ -L "$link" ] && ! is_harbor_link "$link"; then
    echo "install.sh: $link points at $(readlink -- "$link" || true), which is not a Harbor package; leaving it alone. If it is an old Harbor link, remove it and run this again; otherwise run $root/bin/harbor directly" >&2
    exit 1
fi
# A menu entry without Harbor's marker belongs to another program; checked before anything changes.
if { [ -e "$desktop" ] || [ -L "$desktop" ]; } && ! { [ -f "$desktop" ] && grep -q '^X-Harbor-Linux=true$' "$desktop"; }; then
    echo "install.sh: $desktop is another program's menu entry; leaving it alone. Move it aside and run this again for a Harbor menu entry" >&2
    exit 1
fi
ln -sfn -- "$root/bin/harbor" "$link"
echo "Linked $link -> $root/bin/harbor"

icon="$root/share/icons/harbor.png"
[ -f "$icon" ] || icon=utilities-terminal
tmp="$desktop.tmp.$$"
sed -e "s|@EXEC@|\"$root/bin/harbor\"|" -e "s|@ICON@|$icon|" \
    "$root/share/applications/harbor.desktop" > "$tmp"
mv -f -- "$tmp" "$desktop"
echo "Added the menu entry $desktop"

case ":$PATH:" in
    *":$bin_dir:"*) ;;
    *) echo "Note: $bin_dir is not on your PATH; add it, or run $link directly." ;;
esac
echo "Next: run 'harbor setup' to download the model (about 3.3 GB), then 'harbor'."
