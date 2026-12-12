#!/usr/bin/env bash
# Refresh the WhatsApp chats in the familIA Knowledge Base: (optionally fetch
# the backups from Nextcloud), refresh contact names, decrypt the newest full
# backup, export Markdown, then mirror the chats folder to S3.
#
#   scripts/whatsapp_sync.sh
#
# Settings come from the environment and, if present, from $FAMILIA_WA_ENV
# (default ~/.config/familia/whatsapp-sync.env, outside git, chmod 600):
#   WA_KEY_FILE=<file>                  64-digit key (chmod 600)
#   FAMILIA_BUCKET=<docs-bucket-name>   FAMILIA_PREFIX=documents (default)
#   WA_DIR=<dir>                        default ~/Documents/backup/whatsapp; or set
#   WA_BACKUPS_DIR / WA_CHATS_DIR       separately (the chats folder must be named "chats")
#   WA_DB_DIR / WA_CONTACTS / WA_VENV   decrypted DBs, contact map, Python venv
#   WA_DAYS_DIR=<dir>                   (optional) per-day index for familia-mcp conv_* tools
#   NC_URL / NC_USER / NC_APP_PASSWORD  (optional) Nextcloud: contact names over
#                                       CardDAV; NC_PASSWORD is accepted too
#   NC_CERT_SHA256                      pin a self-signed Nextcloud certificate
#   WA_REMOTE_DIR=<folder>              (optional) fetch the backups from that
#                                       Nextcloud folder over WebDAV first
#   WA_CONTACT_FILES="<a.vcf> <b.vcf>"  (optional) extra vCard files
#   WA_UPLOADER=boto3                   upload with whatsapp_s3_sync.py instead of
#                                       sync_docs.sh (no AWS CLI v2 needed)
#   FAMILIA_CONFIG=<file>               familia.config.json for the metadata
#   AWS_REGION=<region>, plus credentials: for unattended runs use the
#   least-privilege IAM user from terraform/iam_whatsapp_sync.tf.
# Under systemd, files passed with LoadCredential= are picked up from
# $CREDENTIALS_DIRECTORY: *.env are sourced, whatsapp.key is the key and
# familia.config.json the metadata config.
# Only the chats folder is uploaded, never the backups folder.
set -euo pipefail
ENV_FILE="${FAMILIA_WA_ENV:-$HOME/.config/familia/whatsapp-sync.env}"
if [ -f "$ENV_FILE" ]; then set -a; . "$ENV_FILE"; set +a; fi
if [ -n "${CREDENTIALS_DIRECTORY:-}" ]; then
  for f in "$CREDENTIALS_DIRECTORY"/*.env; do [ -e "$f" ] && { set -a; . "$f"; set +a; }; done
  [ -f "$CREDENTIALS_DIRECTORY/whatsapp.key" ] && export WA_KEY_FILE="$CREDENTIALS_DIRECTORY/whatsapp.key"
  [ -f "$CREDENTIALS_DIRECTORY/familia.config.json" ] && export FAMILIA_CONFIG="$CREDENTIALS_DIRECTORY/familia.config.json"
fi
export NC_APP_PASSWORD="${NC_APP_PASSWORD:-${NC_PASSWORD:-}}"
: "${WA_KEY_FILE:?}" "${FAMILIA_BUCKET:?}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WA_DIR="${WA_DIR:-$HOME/Documents/backup/whatsapp}"
BACKUPS="${WA_BACKUPS_DIR:-$WA_DIR/backups}"
CHATS="${WA_CHATS_DIR:-$WA_DIR/chats}"
export WA_VENV="${WA_VENV:-$HOME/.local/share/familia/wa-venv}"
PY="$WA_VENV/bin/python"
exec 9>"${RUNTIME_DIRECTORY:-${XDG_RUNTIME_DIR:-/tmp}}/familia-whatsapp-sync.lock"
flock -n 9 || { echo "another run is in progress" >&2; exit 0; }
echo "== $(date -Is) whatsapp sync"
if [ -n "${WA_REMOTE_DIR:-}" ]; then
  "$PY" "$HERE/whatsapp_fetch.py" "$BACKUPS"
fi
# Contact names: refresh the phone -> name map from Nextcloud (CardDAV) and/or
# vCard files. On failure the previous map is kept, so a sync is never lost.
export WA_CONTACTS="${WA_CONTACTS:-$HOME/.local/share/familia/whatsapp-contacts.json}"
if [ -n "${NC_APP_PASSWORD:-}" ] || [ -n "${WA_CONTACT_FILES:-}" ]; then
  # shellcheck disable=SC2086  # WA_CONTACT_FILES is a space-separated list
  "$PY" "$HERE/whatsapp_contacts.py" "$WA_CONTACTS" ${WA_CONTACT_FILES:-} \
    || echo "!! contacts refresh failed; using the previous map" >&2
fi
"$HERE/whatsapp_decrypt.sh" "$BACKUPS" "${WA_DB_DIR:-}" "$CHATS"
if [ "${WA_UPLOADER:-}" = "boto3" ]; then
  "$PY" "$HERE/whatsapp_s3_sync.py" "$CHATS" "$FAMILIA_BUCKET" "${FAMILIA_PREFIX:-documents}/whatsapp" \
    --state "${WA_STATE_DIR:-$(dirname "$CHATS")}/s3-state.json"
else
  "$HERE/sync_docs.sh" "$FAMILIA_BUCKET" "${FAMILIA_PREFIX:-documents}" "$CHATS=whatsapp"
fi
