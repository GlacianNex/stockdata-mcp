#!/usr/bin/env bash
# Write credentials to .env without echoing them or leaving them in shell history.
set -euo pipefail

ENV_FILE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/.env"

echo "Writing to: $ENV_FILE"
echo "Leave any answer blank to skip that setting."
echo

read -r -p "FMP API key: " FMP_KEY
echo
read -r -p "Qualtrim email (optional, press Enter to skip): " QT_USER
if [ -n "$QT_USER" ]; then
  read -r -s -p "Qualtrim password: " QT_PASS
  echo
fi

umask 077
{
  echo "# Written by scripts/set-credentials.sh — this file is gitignored."
  [ -n "${FMP_KEY:-}" ] && echo "FMP_API_KEY=${FMP_KEY}"
  if [ -n "${QT_USER:-}" ]; then
    echo "QUALTRIM_USERNAME=${QT_USER}"
    echo "QUALTRIM_PASSWORD=${QT_PASS}"
  fi
  echo "QUALTRIM_ENABLE_WRITES=false"
} > "$ENV_FILE"
chmod 600 "$ENV_FILE"

echo
echo "Saved. Permissions:"
ls -l "$ENV_FILE" | awk '{print $1, $NF}'
echo
echo "Configured keys (values not shown):"
grep -oE '^[A-Z_]+' "$ENV_FILE" | sed 's/^/  /'
