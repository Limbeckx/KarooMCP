# Proxmox Community Scripts packaging

This directory renders a repository-specific, ready-to-copy contribution for `community-scripts/DevScripts`. It does not create an LXC, deploy anything, publish a repository, or modify Proxmox.

## Render the contribution

The application repository must already be public. Supply its real GitHub owner and repository; no owner is assumed:

```sh
python3 community-scripts/package.py \
  --owner <APP_GITHUB_OWNER> \
  --repo <APP_GITHUB_REPO> \
  --test-url https://github.com/community-scripts/DevScripts/issues/<ISSUE_NUMBER> \
  --ref main \
  --output build/DevScripts
```

Use `--release <EXACT_TAG>` instead of `--ref` to pin a release source archive. The options are mutually exclusive. The output contains exactly:

- `ct/hammerhead-karoo-mcp.sh`
- `install/hammerhead-karoo-mcp-install.sh`
- `json/hammerhead-karoo-mcp.json`

The renderer substitutes the repository, source archive, and DevScripts testing issue URLs and refuses unresolved tokens. Re-running it with identical inputs produces identical file contents.

## Exact DevScripts fork workflow

1. Fork `community-scripts/DevScripts` on GitHub.
2. Clone your fork and create a feature branch:

   ```sh
   git clone https://github.com/<YOUR_GITHUB_USER>/DevScripts.git
   cd DevScripts
   git switch -c feat/hammerhead-karoo-mcp
   ```

3. Open a DevScripts testing issue, then render from this application repository with the public application repository owner/repo, that issue URL, and the ref or release being submitted.
4. Copy the three rendered directories into the root of the DevScripts checkout:

   ```sh
   cp -a build/DevScripts/ct build/DevScripts/install build/DevScripts/json /path/to/DevScripts/
   ```

5. Commit and push the feature branch, then open a pull request from `<YOUR_GITHUB_USER>:feat/hammerhead-karoo-mcp` to `community-scripts/DevScripts:main`.
6. In the PR, state that the app requires Python 3.12+, uses `uv.lock`, runs natively on Alpine/OpenRC, and was tested with the command below. Do not include credentials in the PR or logs.

Test the pushed fork branch from a Proxmox host only when you intentionally want to create a test LXC:

```sh
export COMMUNITY_SCRIPTS_URL=https://raw.githubusercontent.com/<YOUR_GITHUB_USER>/DevScripts/<YOUR_BRANCH>
bash -c "$(curl -fsSL "$COMMUNITY_SCRIPTS_URL/ct/hammerhead-karoo-mcp.sh")"
```

This repository's automated packaging tests are safe and do not touch Proxmox:

```sh
uv run --frozen pytest -q tests/test_community_scripts.py
```

## Metadata and installer inputs

The JSON metadata declares Alpine 3.24, an unprivileged container, and TCP port 3001. Credentials are deliberately **not** JSON `app_vars`: after the application is installed, the setup CLI detects the LXC address, visibly prompts for the Hammerhead client ID, and uses a hidden `getpass` prompt for the client secret.

For unattended Community Scripts installs only, `var_client_id` and `var_client_secret` remain optional environment escape hatches. Set both before invoking the CT script; if either is absent, setup remains interactive. Do not put credentials in the metadata, repository, command line, or logs.

The setup CLI generates a separate MCP bearer key and stores all credentials in `/etc/hammerhead-karoo-mcp.env` with mode `0600`; it never prints secret values. Re-running `hammerhead-karoo-mcp-reconfigure` as root preserves that MCP key while replacing the OAuth credentials. Persistent application state is kept in `/var/lib/hammerhead-karoo-mcp` with mode `0700`. Updates preserve both paths.

## Redirect URI after LXC creation

A new Alpine LXC has a new IP address. You **must change the redirect URI registered with Hammerhead** to an HTTP URL on port 3001 at that new LXC address, with the exact callback path:

```text
http://<NEW_LXC_IP>:3001/oauth/callback
```

The installer derives `<NEW_LXC_IP>` from `eth0` before asking for credentials and reports the exact redirect URI, MCP endpoint, and health endpoint. It configures `HAMMERHEAD_PUBLIC_BASE_URL` locally, but Hammerhead's documented API has no operation for changing a developer application's registered redirect URLs. You must register the displayed exact callback in Hammerhead's developer dashboard.

In automatic URL mode, OpenRC recalculates `HAMMERHEAD_PUBLIC_BASE_URL` from the current `eth0` IPv4 on service start. If DHCP changes the address, update the developer dashboard registration to match. A static DHCP lease is strongly recommended to avoid breaking OAuth callbacks.

Plain HTTP exposes OAuth and MCP traffic to the LAN; use only on a trusted network or put a trusted TLS reverse proxy/VPN in front and register the resulting HTTPS callback instead.

## Native updates and existing installations

The installer and updater resolve the configured GitHub ref once and download the resulting full commit ID. To pin an exact source, set `var_karoo_revision` to the full GitHub commit ID before invoking the script rather than using a short SHA or branch name in that variable. For a reproducible installation, use an installer script from that same published revision. This pins the KarooMCP application archive, not the Community Scripts engine or Alpine packages.

Updates probe the configured bind address and port, not the public callback URL. The native data path must be absolute, have no symlinks, and stay outside the replaceable runtime and Python directories. Before reconfiguring to a custom path, create the directory with owner `hammerhead-karoo-mcp` and mode `0700`. Its parent directories must be traversable by the service account. The helper checks access before stopping the service; it does not change ownership of arbitrary paths.

Only one native update runs at a time. If an interrupted update leaves `/opt/hammerhead-karoo-mcp.update-lock`, first confirm that no update is running and resolve any remaining recovery state. Then remove the empty lock with `rmdir`. If rollback cannot prove the previous service is healthy, keep the private backup reported by the updater and resolve the failure before retrying.

An application update does not replace `/etc/init.d/hammerhead-karoo-mcp` or `/usr/local/sbin/hammerhead-karoo-mcp-reconfigure`. Guests installed with an older script continue to use their existing unit and helper until an administrator refreshes both. In particular, do not rely on fixed public URLs or preserved non-default reconfigure settings on an older unit/helper. Do not rerun the fresh-install script on a guest with existing account data just to replace these files.
