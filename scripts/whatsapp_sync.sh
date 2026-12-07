#!/usr/bin/env bash
# Refresh the WhatsApp chats in the familIA Knowledge Base: decrypt the newest
# backup, export Markdown, then sync the chats folder to S3 (cron-friendly).
#
#   scripts/whatsapp_sync.sh
#
# Settings come from ~/.config/familia/whatsapp-sync.env (outside git, chmod 600):
#   WA_KEY_FILE=~/.config/familia/whatsapp.key   64-digit key file (chmod 600)
#   FAMILIA_BUCKET=<docs-bucket-name>
#   FAMILIA_PREFIX=documents                      (optional, default documents)
#   AWS_REGION=<region>, plus credentials: for unattended runs use the
#   least-privilege IAM user from terraform/iam_whatsapp_sync.tf
#   (export AWS_ACCESS_KEY_ID=... / AWS_SECRET_ACCESS_KEY=...); an SSO
#   AWS_PROFILE also works but its session expires.
# Only the chats/ folder is synced, never the backups folder (it holds the key).
set -euo pipefail
ENV_FILE="${FAMILIA_WA_ENV:-$HOME/.config/familia/whatsapp-sync.env}"
[ -f "$ENV_FILE" ] || { echo "Missing $ENV_FILE" >&2; exit 1; }
set -a; . "$ENV_FILE"; set +a
: "${WA_KEY_FILE:?}" "${FAMILIA_BUCKET:?}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WA_DIR="${WA_DIR:-$HOME/Documents/backup/whatsapp}"   # backups/ in, chats/ out
exec 9>"${XDG_RUNTIME_DIR:-/tmp}/familia-whatsapp-sync.lock"
flock -n 9 || { echo "another run is in progress" >&2; exit 0; }
echo "== $(date -Is) whatsapp sync"
"$HERE/whatsapp_decrypt.sh" "$WA_DIR/backups" "" "$WA_DIR/chats"
"$HERE/sync_docs.sh" "$FAMILIA_BUCKET" "${FAMILIA_PREFIX:-documents}" "$WA_DIR/chats=whatsapp"
