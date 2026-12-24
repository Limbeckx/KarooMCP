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

The MCP endpoint requires `Authorization: Bearer <HAMMERHEAD_MCP_API_KEY>`.
The health and OAuth callback routes remain public so Hammerhead can complete
the authorization redirect.

Register the exact callback URI with Hammerhead. For a host at `192.168.1.81`, that would be `http://192.168.1.81:3001/oauth/callback`; the address is configuration, not hardcoded.

## MCP tools

- `hammerhead_auth_status`
- `hammerhead_authorization_url`
- `hammerhead_create_workout`
- `hammerhead_update_workout`
- `hammerhead_delete_workout`

Every create/update/delete requires `confirm=true`. Create uses a stable SHA-256 of date plus generated ZWO bytes and persists successful receipts, preventing exact duplicate submissions on one server/data volume. Update and delete need a workout ID returned by create or otherwise known to the user.

Workout steps are a discriminated JSON array:

```json
{
  "name": "Tempo and VO2",
  "description": "FTP fractions, not watts",
  "steps": [
    {"type":"warmup", "duration_seconds":600, "power_low":0.45, "power_high":0.75},
    {"type":"steady", "duration_seconds":600, "power":0.88},
    {"type":"intervals", "repeats":5, "on_seconds":180, "off_seconds":180, "on_power":1.15, "off_power":0.5},
    {"type":"free_ride", "duration_seconds":300},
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

For Hermes, connect to `http://HOST:3001/mcp` and configure the static header
`Authorization: Bearer <HAMMERHEAD_MCP_API_KEY>`. Keep this MCP key separate
from the Hammerhead client secret.

## Native Alpine Linux

Python 3.12+, build tools, and libffi headers may be needed for dependency wheels/builds:

```sh
apk add --no-cache python3 py3-pip gcc musl-dev libffi-dev
python3 -m venv .venv
. .venv/bin/activate
pip install --upgrade pip
pip install .
hammerhead-karoo-mcp-setup --env-file .env --data-dir ./data
# The setup command detects the primary IPv4, shows the exact URLs, and prompts
# visibly for client ID while hiding client-secret input.
set -a; . ./.env; set +a
hammerhead-karoo-mcp
```

For unattended setup, pass `--non-interactive` and provide `HAMMERHEAD_CLIENT_ID` and `HAMMERHEAD_CLIENT_SECRET` in the process environment. `--ip`, `--port`, `--host`, `--env-file`, and `--data-dir` are configurable. Avoid `--client-secret` when an environment variable is possible because command arguments may be visible to other users. Reconfiguration preserves the separately generated MCP API key.

The setup command configures the server's local `HAMMERHEAD_PUBLIC_BASE_URL`; it cannot change the developer application in Hammerhead. Hammerhead's documented API has no endpoint for registered redirect URLs, so you must register the displayed exact callback in Hammerhead's developer dashboard.

For production, run under OpenRC or another supervisor as an unprivileged user, keep `data/` private, and terminate TLS at a trusted LAN reverse proxy if the network is not fully trusted. The Community Scripts OpenRC service recalculates its local URL from `eth0` at each start. If DHCP changes the address, update the Hammerhead dashboard callback to match; a static DHCP lease is recommended.

## Development and lock strategy

`pyproject.toml` is the dependency source; `uv.lock` is the reproducible application/development lock. Refresh intentionally with `uv lock --upgrade`, review the diff, then test. Native and Docker production installs use `--no-editable`; Docker creates its environment directly at `/venv`.

```sh
uv sync --extra test --frozen
uv run --frozen pytest -q
```

Tests use mock HTTP transport for provider behavior and never contact Hammerhead. Packaging tests additionally execute the installed console command and local HTTP routes. A real Proxmox LXC/OpenRC installation and a Docker daemon are still required for full deployment verification.

## Security notes

- Never put credentials in Git, tool arguments, chat transcripts, or image layers. `.env` and `data/` are ignored.
- OAuth state is random, one-time, and held in memory; a server restart invalidates outstanding authorization URLs.
- Client credentials are sent as form fields to the documented token endpoint; HTTP Basic authentication is not assumed.
- Token and idempotency files are written with mode `0600`; the data directory should be accessible only to the service account.
- The Community Scripts installation keeps application code and managed Python under `/opt`, owned by root and read-only to the service account. `/etc/hammerhead-karoo-mcp.env` is root-owned mode `0600`; only `/var/lib/hammerhead-karoo-mcp` is writable by the service account.
- Plain HTTP exposes MCP traffic and OAuth codes to the LAN. Prefer HTTPS through a reverse proxy where possible and register that HTTPS callback exactly.
- `/mcp` requires a constant-time-checked bearer key. Also bind/firewall it to trusted clients or place it behind a TLS reverse proxy/VPN; plain HTTP exposes that key on the LAN.
- API error bodies are not returned, to avoid leaking provider details or tokens.

## Limitations

Hammerhead accepts `.zwo` and `.fit`; this server generates and uploads ZWO only. There is no remote reconciliation or workout listing because the API contract provides no list/read endpoint.

Run only one server instance per data directory. Concurrent creates are serialized within that instance. Idempotency relies on a saved receipt for the exact date and payload; it cannot detect an upload Hammerhead accepted if the response or local receipt was lost.
