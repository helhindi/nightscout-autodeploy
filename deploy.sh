#!/usr/bin/env bash
#
# Nightscout autodeploy — single entrypoint
# Bootstraps Ansible deps, generates secrets if missing, runs the playbook,
# verifies the public endpoint.
#
# Usage:
#   ./deploy.sh              # full deploy
#   ./deploy.sh --tags app   # only re-deploy the app
#   ./deploy.sh --check      # dry-run
#

set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
ANSIBLE_DIR="${SCRIPT_DIR}/ansible"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
log()  { echo -e "${BLUE}[$(date +%H:%M:%S)]${NC} $*"; }
ok()   { echo -e "${GREEN}✓${NC} $*"; }
warn() { echo -e "${YELLOW}⚠${NC} $*"; }
err()  { echo -e "${RED}✗${NC} $*" >&2; }

check_deps() {
    local missing=()
    for cmd in ansible ansible-playbook ansible-galaxy ssh openssl curl; do
        command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
    done
    if [ ${#missing[@]} -ne 0 ]; then
        err "Missing dependencies: ${missing[*]}"
        echo "  macOS:  brew install ansible openssh openssl curl"
        echo "  Debian: sudo apt install -y ansible openssh-client openssl curl"
        exit 1
    fi
    ok "Dependencies present"
}

install_collections() {
    log "Installing required Ansible collections..."
    ansible-galaxy collection install -r "${ANSIBLE_DIR}/requirements.yml" --upgrade >/dev/null
    ok "Collections installed"
}

check_inventory() {
    local inv="${ANSIBLE_DIR}/inventory.ini"
    if [ ! -f "$inv" ]; then
        warn "No inventory.ini — copying from example"
        cp "${inv}.example" "$inv"
        err "Edit ${inv} with your VM IP, SSH user and key path, then re-run."
        exit 1
    fi
    ok "Inventory present"
}

check_vars() {
    local vars="${ANSIBLE_DIR}/group_vars/all.yml"
    if [ ! -f "$vars" ]; then
        warn "No group_vars/all.yml — generating with random secrets"
        cp "${vars}.example" "$vars"
        local api_secret mongo_pass
        api_secret=$(openssl rand -hex 24)
        mongo_pass=$(openssl rand -hex 16)
        # Use a delimiter unlikely to appear in the secret
        sed -i.bak "s|REPLACE_WITH_API_SECRET|${api_secret}|" "$vars"
        sed -i.bak "s|REPLACE_WITH_MONGO_PASSWORD|${mongo_pass}|" "$vars"
        rm -f "${vars}.bak"
        warn "Random API_SECRET (48 chars hex) and MONGO_PASSWORD generated."
        warn "You MUST edit ${vars} to set:"
        warn "  - nightscout_domain  (DNS A record must already point to your VM)"
        warn "  - acme_email         (for Let's Encrypt notifications)"
        echo
        read -r -p "Press ENTER once you've edited those, or Ctrl+C to abort... "
    fi

    # Sanity check the must-edit fields
    local domain email
    domain=$(awk -F': ' '/^nightscout_domain:/ {gsub(/"/,"",$2); print $2}' "$vars")
    email=$(awk  -F': ' '/^acme_email:/         {gsub(/"/,"",$2); print $2}' "$vars")
    if [[ "$domain" == "ns.example.com" || -z "$domain" ]]; then
        err "nightscout_domain in ${vars} is still the placeholder. Edit it."
        exit 1
    fi
    if [[ "$email" == "you@example.com" || -z "$email" ]]; then
        err "acme_email in ${vars} is still the placeholder. Edit it."
        exit 1
    fi
    ok "Vars look sane (domain=${domain})"
}

run_playbook() {
    log "Running playbook (this typically takes 3-5 mins on a fresh VM)..."
    cd "$ANSIBLE_DIR"
    ansible-playbook -i inventory.ini site.yml "$@"
}

verify() {
    local domain
    domain=$(awk -F': ' '/^nightscout_domain:/ {gsub(/"/,"",$2); print $2}' \
        "${ANSIBLE_DIR}/group_vars/all.yml")

    log "Verifying https://${domain}/api/v1/status.json (Let's Encrypt may take ~30s)..."
    local i
    for i in $(seq 1 18); do
        if curl -fsS --max-time 5 "https://${domain}/api/v1/status.json" >/dev/null 2>&1; then
            ok "Nightscout is live at https://${domain}"
            echo
            ok "Next steps:"
            echo "    1. Visit https://${domain} and authenticate with the API_SECRET"
            echo "       from ansible/group_vars/all.yml"
            echo "    2. Point your uploader (LoopFollow / Shortcuts / xDrip4iOS) at:"
            echo "       URL:     https://${domain}"
            echo "       SECRET:  (see nightscout_api_secret in group_vars/all.yml)"
            return 0
        fi
        sleep 10
    done
    warn "Endpoint not responding yet."
    warn "SSH in and check: cd /opt/nightscout && sudo docker compose logs -f"
    return 1
}

main() {
    log "Nightscout autodeploy"
    check_deps
    install_collections
    check_inventory
    check_vars
    run_playbook "$@"
    verify
}

main "$@"
