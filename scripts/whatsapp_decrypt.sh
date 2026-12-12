#!/usr/bin/env bash
# Decrypt WhatsApp *.crypt15 backups locally with the 64-digit E2E key.
#
#   scripts/whatsapp_decrypt.sh [INPUT_DIR] [DB_DIR] [CHATS_DIR]
#
# 1. Decrypts every new FULL backup (msgstore.db.crypt15, msgstore-<date>.N.db.crypt15)
#    in INPUT_DIR into DB_DIR (kept local, not synced). Incremental backups
#    (msgstore-increment-*) are zip change sets, not databases, and are skipped.
#    A backup whose encrypted bytes were already decrypted (WhatsApp keeps dated
#    copies of the same file) is skipped too; DB_DIR/sources.sha256 tracks them.
# 2. Exports the database with the most recent message to one Markdown file per
#    chat in CHATS_DIR (default INPUT_DIR/chats, in clear text).
#    If $WA_CONTACTS (default ~/.local/share/familia/whatsapp-contacts.json, see
#    whatsapp_contacts.py) exists, chats and group senders are named from it.
#    If $WA_DAYS_DIR is set, a per-day index is written there too.
#
# The key is asked interactively (hidden) or read from the file in $WA_KEY_FILE, kept only in an environment variable
# of the child process, and never written to disk or put on a command line.
set -euo pipefail

IN="${1:-$HOME/Documents/backup/whatsapp}"
OUT="${2:-$HOME/.local/share/familia/whatsapp-decrypted}"
CHATS="${3:-$IN/chats}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="${WA_VENV:-$HOME/.local/share/familia/wa-venv}"
PY="$VENV/bin/python"

[ -x "$PY" ] || { echo "Missing $VENV (see the WhatsApp section of README.md)" >&2; exit 1; }
mkdir -p "$OUT"; chmod 700 "$OUT"

if [ -n "${WA_KEY_FILE:-}" ]; then
  WA_KEY="$(cat "$WA_KEY_FILE")"          # key file: never echoed
else
  read -r -s -p "64-digit key (hidden): " WA_KEY; echo
fi
WA_KEY="$(printf %s "$WA_KEY" | tr -d '[:space:]' | tr 'A-F' 'a-f')"
[[ "$WA_KEY" =~ ^[0-9a-f]{64}$ ]] || { echo "Key must be 64 hex digits." >&2; exit 1; }
export WA_KEY

shopt -s nullglob
n=0
MANIFEST="$OUT/sources.sha256"; touch "$MANIFEST"; chmod 600 "$MANIFEST"
# The undated file first, so its dated copies are recognised as duplicates.
for f in "$IN"/msgstore.db.crypt15 "$IN"/msgstore-[0-9]*.crypt15; do
  [ -e "$f" ] || continue
  base="$(basename "$f" .crypt15)"                       # msgstore.db or msgstore-2026-11-29.1.db
  if [ "$base" = "msgstore.db" ]; then                   # undated file is overwritten daily: date it by mtime
    base="msgstore-$(date -r "$f" +%Y-%m-%d_%H%M).db"
  fi
  dest="$OUT/$base"
  sum="$(sha256sum "$f" | cut -d' ' -f1)"
  if [ -e "$dest" ]; then
    grep -q "^$sum " "$MANIFEST" || echo "$sum $base" >> "$MANIFEST"
    echo "skip   $base (already decrypted)"; continue
  fi
  if prev="$(grep -m1 "^$sum " "$MANIFEST")"; then
    echo "skip   $base (same backup as ${prev#* })"; continue
  fi
  tmp="$dest.part"
  if "$PY" - "$f" "$tmp" <<'PYEOF'
import os, sys
from wa_crypt_tools.wadecrypt import main
sys.argv = ["wadecrypt", os.environ["WA_KEY"], sys.argv[1], sys.argv[2], "-y"]
sys.exit(main())
PYEOF
  then
    if "$PY" - "$tmp" <<'PYEOF'
import sqlite3, sys
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
names = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
counts = {t: c.execute(f"select count(*) from {t}").fetchone()[0] for t in ("chat", "message") if t in names}
print("       integrity:", "ok" if ok else "FAILED", counts)
sys.exit(0 if ok and counts.get("message") else 1)
PYEOF
    then mv "$tmp" "$dest"; chmod 600 "$dest"; echo "$sum $base" >> "$MANIFEST"; echo "done   $base"; n=$((n+1))
    else rm -f "$tmp"; echo "FAILED verification: $base" >&2; fi
  else
    rm -f "$tmp"; echo "FAILED decrypt: $base (wrong key?)" >&2
  fi
done
unset WA_KEY
echo "$n new database(s) in $OUT"

# Newest by content (latest message), not by file time: a re-decrypted old
# backup must not replace a newer export.
latest="$("$PY" - "$OUT" <<'PYEOF'
import glob, sqlite3, sys
best = (-1, "")
for p in glob.glob(f"{sys.argv[1]}/*.db"):
    try:
        ts = sqlite3.connect(f"file:{p}?mode=ro", uri=True).execute("select max(timestamp) from message").fetchone()[0] or 0
    except sqlite3.Error:
        continue
    best = max(best, (ts, p))
print(best[1])
PYEOF
)"
if [ -n "$latest" ]; then
  echo "exporting $(basename "$latest")"
  CONTACTS="${WA_CONTACTS:-$HOME/.local/share/familia/whatsapp-contacts.json}"
  args=("$latest" "$CHATS")
  [ -f "$CONTACTS" ] && args+=("$CONTACTS")
  [ -n "${WA_DAYS_DIR:-}" ] && args+=(--days "$WA_DAYS_DIR")   # per-day index for familia-mcp
  "$PY" "$HERE/whatsapp_export_md.py" "${args[@]}"
else
  echo "no decrypted database to export" >&2
fi
