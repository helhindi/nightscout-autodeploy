#!/usr/bin/env bash
#
# Verify that the Glooko bridge is delivering CGM data into Nightscout.
# Run from your Mac after ./deploy.sh completes.
#
# Usage: ./scripts/verify-glooko.sh
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ANSIBLE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)/ansible"
VARS="${ANSIBLE_DIR}/group_vars/all.yml"

get_var() { awk -F': ' -v k="^$1:" '$0 ~ k {gsub(/"/,"",$2); print $2}' "$VARS"; }

DOMAIN=$(get_var nightscout_domain)
API_SECRET=$(get_var nightscout_api_secret)

if [ -z "$DOMAIN" ] || [ "$DOMAIN" = "ns.example.com" ]; then
    echo "✗ nightscout_domain not set in $VARS"; exit 1
fi

echo "→ Checking https://${DOMAIN}/api/v1/entries.json"

# Nightscout expects the sha1 hex digest of the raw API secret as the
# api-secret header value.
SHA=$(printf '%s' "$API_SECRET" | shasum -a 1 | awk '{print $1}')

resp=$(curl -fsS --max-time 10 \
    -H "api-secret: ${SHA}" \
    "https://${DOMAIN}/api/v1/entries.json?count=5")

count=$(echo "$resp" | jq 'length')

if [ "$count" -eq 0 ]; then
    echo "✗ Nightscout has no entries yet."
    echo "  If the bridge just started, wait ~10 minutes — first Glooko poll"
    echo "  has to authenticate, sync history, then forward."
    echo "  Tail the bridge with:"
    echo "    ssh root@<vm> 'docker logs -f glooko-bridge'"
    exit 1
fi

echo "✓ Found ${count} entries."
echo
echo "Latest:"
echo "$resp" | jq '.[0] | {dateString, sgv, direction, device}'
echo

# Check the most recent entry's age
latest_ms=$(echo "$resp" | jq -r '.[0].date')
now_ms=$(( $(date +%s) * 1000 ))
age_min=$(( (now_ms - latest_ms) / 60000 ))

echo "Most recent reading is ${age_min} minutes old."
if [ "$age_min" -gt 90 ]; then
    echo "⚠ That's stale. Glooko normally receives from CamAPS roughly hourly,"
    echo "  so >90 min suggests CamAPS isn't uploading."
    echo "  Check CamAPS FX → Settings → Data Sharing."
elif [ "$age_min" -gt 60 ]; then
    echo "→ Expected for the Glooko bridge (CamAPS→Glooko cadence is ~hourly)."
else
    echo "✓ Fresh."
fi
