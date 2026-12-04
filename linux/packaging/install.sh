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

uninstall() {
    if [ -L "$link" ]; then
        # Only a link into a Harbor package: someone else's ~/.local/bin/harbor stays.
        target=$(readlink -- "$link" || true)
        resolved=$(readlink -f -- "$link" 2>/dev/null || true)
        ours=0
        case "$resolved" in
            */bin/harbor)
                pkg=$(dirname -- "$(dirname -- "$resolved")")
                [ -d "$pkg/lib/harbor/shell/harbor_shell" ] && ours=1 ;;
        esac
        if [ "$ours" = 0 ] && [ ! -e "$link" ]; then
            case "$target" in
                *harbor-linux-*/bin/harbor) ours=1 ;;
            esac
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
    echo "install.sh: $link exists and is not a link; leaving it alone" >&2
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
