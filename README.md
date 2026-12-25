# Hammerhead Karoo MCP

Self-hosted Streamable HTTP MCP server for authorizing with Hammerhead and uploading, replacing/rescheduling, or deleting Karoo structured workouts. It does **not** expose a list/read tool because Hammerhead's documented API has no workout list endpoint.

## Test on Proxmox VE

After pushing this directory to the `main` branch of
[`Limbeckx/KarooMCP`](https://github.com/Limbeckx/KarooMCP), run this command in
the **Proxmox host shell** as root:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Limbeckx/KarooMCP/main/ct/hammerhead-karoo-mcp.sh)"
```

The Community Scripts engine creates an unprivileged Alpine 3.24 LXC. During
installation it detects the LXC address, asks for the Hammerhead client ID, and
asks for the client secret using hidden input. No client credentials belong in
GitHub.

At the end, copy the displayed callback URL into the Hammerhead developer
dashboard. Hammerhead has no API for changing a developer application's allowed
redirect URLs. A static DHCP lease for the LXC is recommended.

Inside the completed LXC:

```bash
rc-service hammerhead-karoo-mcp status
hammerhead-karoo-mcp-reconfigure
```

The generated MCP bearer key is stored in
`/etc/hammerhead-karoo-mcp.env`; it is not printed during installation.

## Endpoints

- MCP: `http://HOST:3001/mcp`
- OAuth callback: `http://HOST:3001/oauth/callback`
- Health: `http://HOST:3001/health`

Send the `Authorization` header with `Bearer ` followed by `HAMMERHEAD_MCP_API_KEY`.
The health and OAuth callback routes remain public so Hammerhead can complete
the authorization redirect.

Register the exact callback URI with Hammerhead. For a host at `192.168.1.81`, that would be `http://192.168.1.81:3001/oauth/callback`; the address is configuration, not hardcoded.

## MCP tools

- `hammerhead_auth_status`
- `hammerhead_authorization_url`
- `hammerhead_create_workout`
- `hammerhead_update_workout`
- `hammerhead_delete_workout`

Every create/update/delete requires `confirm=true`. One server instance serializes creates and reuses a saved receipt for the exact date and generated workout. Update and delete need a workout ID returned by create or otherwise known to the user. See [Limitations](#limitations) for what happens if a receipt is lost.

Workout steps are a discriminated JSON array. Durations and repeat counts must be positive JSON integers, not strings or booleans. Workout text must be valid in XML 1.0 and fit within FIT string limits. Create and update upload FIT (`workout.fit`); ZWO generation is retained only as a deprecated compatibility helper for old receipt matching and tests.

Power values are FTP fractions (`0.85` means 85% FTP). HR ranges use integer bpm and are encoded as FIT absolute HR values (`bpm + 100`). Each step requires exactly one power or HR target. A target-less `free_ride` is not supported for FIT because Hammerhead ignores open FIT steps without targets.

```json
{
  "name": "Tempo and VO2",
  "description": "FTP fractions, not watts",
  "steps": [
    {"type":"warmup", "duration_seconds":600, "power_low":0.45, "power_high":0.75},
    {"type":"steady", "duration_seconds":600, "power":0.88},
    {"type":"intervals", "repeats":5, "on_seconds":180, "off_seconds":180, "on_power":1.15, "off_power":0.5},
    {"type":"steady", "duration_seconds":300, "hr_low":130, "hr_high":145},
    {"type":"cooldown", "duration_seconds":600, "power_low":0.7, "power_high":0.4}
  ]
}
```

## Docker Compose (recommended)

```sh
cp .env.example .env
# Edit .env locally. Never commit it.
# Generate HAMMERHEAD_MCP_API_KEY, e.g. with: openssl rand -hex 32
docker compose build
docker compose up -d
curl http://127.0.0.1:3001/health
```

Set `HAMMERHEAD_PUBLIC_BASE_URL` to the LAN-reachable scheme, host, and port. Its derived callback must exactly equal the callback registered with Hammerhead. The Compose service runs as non-root, drops capabilities, uses a read-only root filesystem, and persists tokens/receipts in a named volume.

Then invoke `hammerhead_authorization_url` through MCP, open the returned URL in a browser, and complete consent. Hammerhead redirects directly to this Linux host.

For Hermes, connect to `http://HOST:3001/mcp`. Configure the static `Authorization` header with `Bearer ` followed by the MCP API key. Keep it separate from the Hammerhead client secret.

## Native Alpine Linux

Python 3.12+, build tools, and libffi headers may be needed for dependency wheels/builds:

```sh
apk add --no-cache python3 py3-pip gcc musl-dev libffi-dev
python3 -m venv .venv
. .venv/bin/activate
pip install --upgrade pip
pip install .
hammerhead-karoo-mcp-setup --env-file .env --env-format shell --data-dir "$PWD/data"
# The setup command detects the primary IPv4, shows the exact URLs, and prompts
# visibly for client ID while hiding client-secret input.
set -a; . ./.env; set +a
hammerhead-karoo-mcp
```

For unattended setup, pass `--non-interactive` and provide `HAMMERHEAD_CLIENT_ID` and `HAMMERHEAD_CLIENT_SECRET` in the process environment, not on the command line. The setup CLI preserves an existing MCP API key in both plain `.env` and generated `export` formats. Use `--env-format shell` for a file sourced by a shell, or `--env-format dotenv` for literal dotenv values. Shell mode accepts static assignments, not expansion or commands. Setup retains the configured bind host, port, and data directory unless you override them. Use `--public-base-url` to set a fixed public URL or `--auto-public-base-url` to resume IPv4 detection.

Stop the server before reconfiguring and use the same environment file and data directory it runs with. Setup will not clear or reactivate existing tokens or receipts if it cannot match them to the previous configuration, including its absolute data path. Restore the verified previous configuration or explicitly choose an empty data directory. When changing credentials by hand or in Docker, do not reuse an old account’s data volume: changing environment variables alone does not reset its tokens or receipts.

The setup command configures the server's local `HAMMERHEAD_PUBLIC_BASE_URL`; it cannot change the developer application in Hammerhead. Hammerhead's documented API has no endpoint for registered redirect URLs, so you must register the displayed exact callback in Hammerhead's developer dashboard.

For production, run under OpenRC or another supervisor as an unprivileged user, keep `data/` private, and terminate TLS at a trusted LAN reverse proxy if the network is not fully trusted. The Community Scripts OpenRC service recalculates automatic URLs from `eth0` at start and preserves fixed URLs. Native updates refresh the installed OpenRC unit and reconfigure helper from the application archive and restore the previous copies if activation fails; see the [native update notes](community-scripts/README.md#native-updates-and-existing-installations). If DHCP changes an automatic URL, update the Hammerhead callback registration; a static lease is recommended.

## Development and lock strategy

`pyproject.toml` is the dependency source; `uv.lock` is the reproducible application/development lock. Refresh intentionally with `uv lock --upgrade`, review the diff, then test. Native and Docker production installs use `--no-editable`; Docker creates its environment directly at `/venv`.

```sh
uv sync --extra test --frozen
uv run --frozen pytest -q
```

Automated provider tests use mock HTTP and never contact Hammerhead. GitHub CI builds and starts the Alpine Docker image. A fresh unprivileged Alpine/OpenRC Proxmox LXC, reboot, update, and forced rollback were tested at revision `42e0309` using the default configuration. That does not verify later revisions or alternate settings on Proxmox. Physical ARM64 and live Hammerhead OAuth/workout testing remain open.

## Security notes

- Never put credentials in Git, tool arguments, chat transcripts, or image layers. `.env` and `data/` are ignored.
- OAuth authorization URLs expire after 10 minutes and can be used once. At most 128 are pending per server; a restart invalidates them.
- Client credentials are sent as form fields to the documented token endpoint; HTTP Basic authentication is not assumed.
- Token and idempotency files are written with mode `0600`; the data directory should be accessible only to the service account.
- The Community Scripts installation keeps the application and managed Python root-owned under `/opt`. `/etc/hammerhead-karoo-mcp.env` is root-owned mode `0600`. The service writes state only to its private data directory (default `/var/lib/hammerhead-karoo-mcp`).
- Plain HTTP exposes MCP traffic and OAuth codes to the LAN. Prefer HTTPS through a reverse proxy where possible and register that HTTPS callback exactly.
- `/mcp` requires a constant-time-checked bearer key. Also bind/firewall it to trusted clients or place it behind a TLS reverse proxy/VPN; plain HTTP exposes that key on the LAN.
- API error bodies are not returned, to avoid leaking provider details or tokens.

## Limitations

Hammerhead accepts `.zwo` and `.fit`; this server generates and uploads FIT only so HR ranges are preserved. There is no remote reconciliation or workout listing because the API contract provides no list/read endpoint.

Run only one server instance per data directory. Concurrent creates are serialized within that instance. Idempotency relies on a saved receipt for the exact date and payload; it cannot detect an upload Hammerhead accepted if the response or local receipt was lost. Corrupt saved receipts block creates until they are restored or repaired. If saved OAuth tokens are corrupt, reauthorize instead of editing them by hand.
