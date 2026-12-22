# Glooko → Nightscout bridge

Optional sidecar that pulls CGM readings from Glooko and forwards them into
your Nightscout. Use this when no direct iOS uploader is available, e.g. a
CamAPS FX-only setup without xDrip4iOS / LoopFollow uploader access.

## How it works

CamAPS FX on iOS writes to Glooko roughly hourly. This bridge runs on your VPS
inside the internal Docker network, logs into Glooko as you, polls for new
readings, and POSTs them to `http://nightscout:1337/api/v1/entries`.
Communication with Nightscout stays on the internal network — your data never
egresses the VM for the internal hop.

Powered by [`nightscout/nightscout-connect`](https://github.com/nightscout/nightscout-connect).

## Latency

| Hop | Cadence |
|---|---|
| FreeStyle Libre 3 → CamAPS FX app | 1 min (in-app only) |
| CamAPS FX → Glooko cloud | ~60 min |
| Glooko → this bridge | `glooko_fetch_interval` (default 5 min) |
| **Total: sensor → Nightscout** | **up to ~65 min** |

The CamAPS → Glooko upload cadence is the bottleneck. Polling faster than
5 minutes buys nothing because Glooko itself doesn't receive more frequently.
If you need near-real-time, use xDrip4iOS as an iPhone-side uploader in
parallel.

## Enable

1. Edit `ansible/group_vars/all.yml`:

   ```yaml
   glooko_bridge_enabled: true
   glooko_email: "your-glooko-login@example.com"
   glooko_password: "your-glooko-password"
   glooko_region: "eu"               # UK users use 'eu'
   glooko_fetch_interval: 300        # seconds
   ```

2. Deploy just the relevant parts:

   ```bash
   ./deploy.sh --tags nightscout,glooko
   ```

3. Verify:

   ```bash
   ./scripts/verify-glooko.sh
   ```

First run takes ~2-3 min (clone `nightscout-connect` + `npm install`), then
another 5-10 min before the first Glooko sync propagates.

## Operational commands

```bash
# Tail the bridge
ssh root@<vm> 'docker logs -f glooko-bridge'

# Restart just the bridge (after editing vars)
ssh root@<vm> 'cd /opt/nightscout && docker compose restart glooko-bridge'

# Force a fresh clone (e.g. after an upstream fix)
ssh root@<vm> '
  cd /opt/nightscout
  docker compose down glooko-bridge
  docker volume rm nightscout_glooko-bridge-src
  docker compose up -d glooko-bridge
'
```

## Disable

```yaml
# ansible/group_vars/all.yml
glooko_bridge_enabled: false
```

Then `./deploy.sh --tags nightscout` — the service is removed from the compose
file on next render.

## Known issues

- **2FA on Glooko is not supported** by `nightscout-connect`. Turn off 2FA on
  your Glooko account, or use an iPhone-side uploader instead.
- **Password changes lock the bridge out.** It uses exponential backoff (good
  — so your Glooko account doesn't get locked) but you must update
  `glooko_password` in `group_vars/all.yml` and redeploy.
- **EU endpoint** was flaky in older `nightscout-connect` versions. This role
  uses the `main` branch by default; pin `glooko_bridge_git_ref` to a known
  commit SHA if upstream breaks.
- **Historical backfill is limited.** The bridge only pulls recent readings
  on startup, not your full Glooko history.

## Why git-clone at runtime instead of a prebuilt image?

`nightscout-connect` has no maintained image on Docker Hub. Building our own
and pushing would couple this repo to a container registry. Cloning at first
start into a named volume keeps the stack self-contained and avoids a
supply-chain dependency you don't control. Subsequent restarts skip the clone
(the volume persists), so container starts are fast after the first.
