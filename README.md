# nightscout-autodeploy

End-to-end automation to take a vanilla Ubuntu 22.04+ VPS from **unconfigured**
to a **production-ready Nightscout instance** with HTTPS, in one command.

Designed for a CamAPS FX → Apple Health → Nightscout setup on iOS, but works
for any Nightscout use case.

```
                 ┌─────────────────────────────────────────────────┐
   You: ────────►│  ./deploy.sh                                    │
                 │     │                                            │
                 │     ├── Ansible (idempotent)                     │
                 │     │     ├── hardening: UFW, fail2ban, sshd     │
                 │     │     ├── docker:    engine + compose v2     │
                 │     │     └── nightscout: compose stack          │
                 │     │                                            │
                 │     └── Health check the public HTTPS endpoint   │
                 └─────────────────────────────────────────────────┘
                                       │
                                       ▼
                  ┌────────────────────────────────────────┐
                  │ VPS (Oracle Free / Hetzner / OVH)      │
                  │  ┌─────────┐  ┌────────────┐  ┌──────┐ │
                  │  │ Traefik │──│ Nightscout │──│Mongo │ │
                  │  │ :80,443 │  │   :1337    │  │      │ │
                  │  │  +ACME  │  │            │  │      │ │
                  │  └─────────┘  └────────────┘  └──────┘ │
                  └────────────────────────────────────────┘
```

## Why this stack

| Concern             | Choice                                | Why                                                    |
|---------------------|---------------------------------------|--------------------------------------------------------|
| Provisioning        | Ansible                               | Idempotent, no agent, runs from your laptop            |
| App orchestration   | Docker Compose v2                     | Right size for a single-node service                   |
| Reverse proxy + TLS | Traefik v3 with Let's Encrypt        | Automatic HTTPS, no nginx config to maintain           |
| Database            | Mongo 6, internal-only network       | Not exposed to the public IP                           |
| Firewall            | UFW                                   | Only 22, 80, 443 open                                  |
| SSH                 | Hardened (no root, key-only, MaxAuth) | Standard baseline                                      |
| Updates             | unattended-upgrades                   | Security patches apply themselves                      |
| Brute force         | fail2ban                              | Standard SSH protection                                |

## Prerequisites

On your laptop:

```bash
# macOS
brew install ansible openssh openssl curl

# Debian/Ubuntu
sudo apt install -y ansible openssh-client openssl curl
```

A VM with:
- Ubuntu 22.04 or 24.04 (ARM or x86 — the playbook detects)
- A public IP
- Your SSH public key in `~/.ssh/authorized_keys` of the user you'll connect as
- Inbound TCP 22/80/443 allowed at the cloud provider's network layer
  (Oracle Cloud's default Security List blocks these — fix in the OCI console
  before running)

A DNS record:
- An `A` record for your chosen subdomain pointing at the VM's public IP
- Already propagated (`dig +short ns.example.com` should return your VM IP)
- This must exist *before* you deploy or Let's Encrypt's HTTP-01 challenge fails

## Quickstart

```bash
git clone https://github.com/<you>/nightscout-autodeploy.git
cd nightscout-autodeploy

./deploy.sh
```

On first run the script will:

1. Check you have `ansible`, `ssh`, `openssl`, `curl`
2. Install required Ansible collections (`community.docker`, `community.general`)
3. Copy `inventory.ini.example` → `inventory.ini` if missing — exits and asks
   you to edit (VM IP, SSH user, key path)
4. On second run: copy `group_vars/all.yml.example` → `group_vars/all.yml` if
   missing, **generate random `API_SECRET` (48 hex chars)** and `MONGO_PASSWORD`
   (32 hex chars), and prompt you to edit `nightscout_domain` + `acme_email`
5. Run the playbook
6. Verify `https://<your-domain>/api/v1/status.json` returns 200

Total time on a fresh Oracle ARM VM: ~4 minutes.

## What gets configured

### Hardening role
- UFW: deny inbound by default, allow 22/80/443 only
- sshd: `PermitRootLogin no`, `PasswordAuthentication no`, `MaxAuthTries 3`
- fail2ban: enabled and running
- unattended-upgrades: enabled for security patches

### Docker role
- Docker CE + Compose v2 plugin from Docker's official apt repo
- Multi-arch aware (auto-selects `arm64` vs `amd64`)
- Non-root `nightscout` user added to `docker` group, owns `/opt/nightscout`

### Nightscout role
- Renders `docker-compose.yml` and `.env` (mode 0600) into `/opt/nightscout`
- Builds Nightscout from the pinned fork commit, pulls the other images, brings stack up
- Waits for `http://127.0.0.1:1337/api/v1/status.json` to return 200

## Common operations

```bash
# Re-run only the app (e.g. after editing group_vars)
./deploy.sh --tags app

# Dry run
./deploy.sh --check

# Just the hardening role
./deploy.sh --tags hardening

# SSH to the VM and inspect the stack
ssh ubuntu@your.vm.ip
sudo -u nightscout -H bash -c 'cd /opt/nightscout && docker compose ps'
sudo -u nightscout -H bash -c 'cd /opt/nightscout && docker compose logs -f nightscout'
```

### Upgrading Nightscout

Nightscout is built on the VM from the fork commit pinned in
`ansible/roles/nightscout/defaults/main.yml`. To upgrade, change
`nightscout_build_ref` to a newer full commit SHA and run `./deploy.sh --tags app`.
The old version keeps running while the new one builds. Building needs about 2 GB
of free memory (RAM plus swap).

Before the Nightscout image changes, the database is dumped to
`/opt/nightscout/backups/`. Old backups are not deleted. To restore one:

```bash
sudo -u nightscout -H bash -c 'cd /opt/nightscout && docker compose stop nightscout'
sudo cat /opt/nightscout/backups/FILE.archive.gz | sudo docker exec -i nightscout-mongo sh -c 'mongorestore --archive --gzip --drop --authenticationDatabase admin -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD"'
sudo -u nightscout -H bash -c 'cd /opt/nightscout && docker compose start nightscout'
```

To go back to the published image, set `nightscout_build_ref: ""` in
`group_vars/all.yml` and redeploy.

### Supplies page

`https://<your-domain>/status` shows the cartridge, cannula, battery and sensor in
use, with a calendar and a searchable log. It is part of the Nightscout fork, and
replaces the separate status app that used to run there. Logging a change needs the
API secret, once per device. The published Nightscout image does not have this page.

### One-off: old cartridge units counted as insulin

The old `/status` used to save cartridge units as `insulin`, which Nightscout counts as a
delivered dose in IOB and reports. They are now saved as `cartridgeUnits`. After
deploying that change, convert the entries already saved by running this on the VM.
Only cartridge entries are touched, and the number is kept:

```bash
sudo docker exec nightscout-mongo sh -c 'mongosh --quiet -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin nightscout --eval "db.treatments.updateMany({eventType: \"Insulin Change\", insulin: {\$gt: 0}}, {\$rename: {insulin: \"cartridgeUnits\"}})"' && sudo docker restart nightscout
```

## Pointing CamAPS FX data at it (the bridge)

Once your endpoint is live, you have three viable bridges:

1. **LoopFollow** (iOS, TestFlight) — reads HealthKit, posts to Nightscout. Best
   user experience, but TestFlight invites are limited.
2. **iOS Shortcuts automation** — read latest blood glucose from HealthKit on a
   timer, POST to `https://<your-domain>/api/v1/entries` with header
   `api-secret: <sha1 of API_SECRET>`. Crude but no app store dependency.
3. **xDrip4iOS** (TestFlight) — runs as full data hub, can upload directly to
   Nightscout. Conflicts with CamAPS FX's CGM ownership though.

## Security notes

- `group_vars/all.yml` and `inventory.ini` are gitignored. Don't force-add them.
- The MongoDB container exposes **no public port** — only the `internal`
  bridge network can reach it.
- The Nightscout container binds `1337` to `127.0.0.1` only; public access is
  via Traefik on `443`.
- Let's Encrypt certs persist in `./traefik/letsencrypt/acme.json` (mode 0600).
- For production: pin image tags to SHAs in `group_vars/all.yml` rather than
  `:latest` / `:6.0` / `:v3.1`.

## Cost reality check

| Provider                        | Cost      | Notes                               |
|---------------------------------|-----------|-------------------------------------|
| Oracle Cloud Free (Ampere ARM)  | £0        | 4 vCPU / 24 GB RAM. Capacity flaky. |
| Hetzner CX22 (Ubuntu)           | ~£4/mo    | 2 vCPU / 4 GB RAM. Just works.      |
| OVH VPS Starter                 | ~£3.50/mo | 1 vCPU / 2 GB. Adequate.            |

The Mongo container is the memory hog. 1 GB RAM is enough for a single user
but tight; 2 GB is comfortable.

## Roadmap (left as exercises)

- `terraform/` directory to provision the Oracle/Hetzner VM itself
- GitHub Actions workflow that runs `./deploy.sh` on push to main
- Restic + B2 backups of the Mongo volume
- Pin image SHAs and add Renovate config

## Licence

MIT — do whatever, no warranty.
