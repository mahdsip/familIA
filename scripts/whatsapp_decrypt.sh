#!/usr/bin/env bash
# Decrypt WhatsApp *.crypt15 backups locally with the 64-digit E2E key.
#
#   scripts/whatsapp_decrypt.sh [INPUT_DIR] [DB_DIR] [CHATS_DIR]
#
# 1. Decrypts every new msgstore*.crypt15 in INPUT_DIR into DB_DIR (kept local, not synced).
# 2. Exports the newest database to one Markdown file per chat in CHATS_DIR
#    (default INPUT_DIR/chats, inside the Nextcloud-synced folder, in clear text).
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
for f in "$IN"/msgstore*.crypt15; do
  base="$(basename "$f" .crypt15)"                       # msgstore.db or msgstore-2026-11-29.1.db
  if [ "$base" = "msgstore.db" ]; then                   # undated file is overwritten daily: date it by mtime
    base="msgstore-$(date -r "$f" +%Y-%m-%d_%H%M).db"
  fi
  dest="$OUT/$base"
  if [ -e "$dest" ]; then echo "skip   $base (already decrypted)"; continue; fi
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
    then mv "$tmp" "$dest"; chmod 600 "$dest"; echo "done   $base"; n=$((n+1))
    else rm -f "$tmp"; echo "FAILED verification: $base" >&2; fi
  else
    rm -f "$tmp"; echo "FAILED decrypt: $base (wrong key?)" >&2
  fi
done
unset WA_KEY
echo "$n new database(s) in $OUT"

latest="$(ls -1t "$OUT"/*.db 2>/dev/null | head -1 || true)"
if [ -n "$latest" ]; then
  echo "exporting $(basename "$latest")"
  "$PY" "$HERE/whatsapp_export_md.py" "$latest" "$CHATS"
else
  echo "no decrypted database to export" >&2
fi
