#!/usr/bin/env bash
# Restore ~/.moe/cache from the backup install_cache_fixtures.sh recorded when
# it installed the fixtures (or a specific one: pass its full path as $1). The
# most recent ~/.moe/cache_backup_* is used only when no install is on record,
# since an older session's backup would put stale content back.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FIXTURES="$ROOT/test_fixtures/cache"
CACHE="$HOME/.moe/cache"
MARKER="$CACHE/.harbor_fixtures_installed"

BACKUP=""
if [ "${1:-}" != "" ]; then
  BACKUP="$1"
elif [ -f "$MARKER" ]; then
  IFS= read -r BACKUP < "$MARKER" || true
  if [ -z "$BACKUP" ]; then
    # The fixtures went into a cache with no real content: there is nothing to
    # put back, so only the fixture copies are removed (Harbor re-syncs).
    for file in "$CACHE"/*.txt; do
      [ -f "$file" ] || continue
      if cmp -s "$file" "$FIXTURES/${file##*/}" 2>/dev/null; then rm -f "$file"; fi
    done
    rm -f "$MARKER"
    echo "no cache backup found for this install: there was no real cache to back up." >&2
    echo "Removed the fixtures; Harbor rebuilds the cache on its next sync." >&2
    exit 1
  fi
  if [ ! -d "$BACKUP" ]; then
    echo "the recorded cache backup $BACKUP is missing — nothing was restored." >&2
    echo "Pass the backup to restore as an argument if you still have it." >&2
    exit 1
  fi
else
  BACKUP="$(ls -dt "$HOME"/.moe/cache_backup_* 2>/dev/null | head -1 || true)"
fi

if [ -z "${BACKUP:-}" ] || [ ! -d "$BACKUP" ]; then
  echo "no cache backup found under ~/.moe/cache_backup_* — nothing to restore." >&2
  echo "(if you never ran install_cache_fixtures.sh, your real cache was never touched.)" >&2
  exit 1
fi

HAS_FILES=""
for file in "$BACKUP"/*.txt; do
  if [ -f "$file" ]; then HAS_FILES=1; break; fi
done
if [ -z "$HAS_FILES" ]; then
  echo "the backup at $BACKUP holds no .txt cache files — nothing was restored." >&2
  exit 1
fi

mkdir -p "$CACHE"
cp -p "$BACKUP"/*.txt "$CACHE"/
chmod 600 "$CACHE"/*.txt
rm -f "$MARKER"
echo "✓ restored real cache from $BACKUP"
echo "Restart the Harbor backend (or the whole app) for it to pick this up."
echo ""
echo "Once you've confirmed it looks right, you can remove the backup dir:"
echo "  rm -rf \"$BACKUP\""
