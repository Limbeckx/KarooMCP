#!/usr/bin/env bash

# Copyright (c) 2021-2026 community-scripts ORG
# Author: Eyup Ciftci
# License: Apache-2.0 | https://github.com/Limbeckx/KarooMCP/raw/main/LICENSE
# Source: https://github.com/Limbeckx/KarooMCP

source /dev/stdin <<<"$FUNCTIONS_FILE_PATH"
color
verb_ip6
catch_errors
setting_up_container
network_check
update_os

setup_alpine() {
 msg_info "Installing Dependencies"
 $STD apk add --no-cache ca-certificates curl tar
 export UV_PYTHON_INSTALL_DIR="/opt/hammerhead-karoo-mcp-python"
 PYTHON_VERSION="3.12" setup_uv
 install -d -m 0755 "$UV_PYTHON_INSTALL_DIR"
 msg_ok "Installed Dependencies"

 msg_info "Installing Hammerhead Karoo MCP"
 mkdir -p /opt/hammerhead-karoo-mcp
 curl -fsSL "https://codeload.github.com/Limbeckx/KarooMCP/tar.gz/main" | tar -xz --strip-components=1 -C /opt/hammerhead-karoo-mcp
 cd /opt/hammerhead-karoo-mcp || exit 1
 $STD uv sync --frozen --no-dev --no-editable --python 3.12
 addgroup -S hammerhead-karoo-mcp
 adduser -S -D -H -h /var/lib/hammerhead-karoo-mcp -s /sbin/nologin -G hammerhead-karoo-mcp hammerhead-karoo-mcp
 install -d -o hammerhead-karoo-mcp -g hammerhead-karoo-mcp -m 0700 /var/lib/hammerhead-karoo-mcp
 chmod 0700 /var/lib/hammerhead-karoo-mcp
 chown -R root:root /opt/hammerhead-karoo-mcp "$UV_PYTHON_INSTALL_DIR"
 find /opt/hammerhead-karoo-mcp "$UV_PYTHON_INSTALL_DIR" -type d -exec chmod 0755 {} +
 find /opt/hammerhead-karoo-mcp "$UV_PYTHON_INSTALL_DIR" -type f ! -perm /111 -exec chmod 0644 {} +
 msg_ok "Installed Hammerhead Karoo MCP"

 LXC_IP="$(ip -4 -o addr show dev eth0 | awk 'NR == 1 {split($4, address, "/"); print address[1]}')"
 if [[ -z "$LXC_IP" ]]; then
  msg_error "Could not derive the Alpine LXC IPv4 address from eth0"
  exit 1
 fi

 msg_info "Configuring Hammerhead Karoo MCP"
 SETUP_ARGS=(
  --ip "$LXC_IP"
  --env-file /etc/hammerhead-karoo-mcp.env
  --data-dir /var/lib/hammerhead-karoo-mcp
  --port 3001
 )
 if [[ -n "${var_client_id:-}" && -n "${var_client_secret:-}" ]]; then
  HAMMERHEAD_CLIENT_ID="${var_client_id:-}" HAMMERHEAD_CLIENT_SECRET="${var_client_secret:-}" \
   .venv/bin/hammerhead-karoo-mcp-setup "${SETUP_ARGS[@]}" --non-interactive
 else
  HAMMERHEAD_CLIENT_ID="${var_client_id:-}" HAMMERHEAD_CLIENT_SECRET="${var_client_secret:-}" \
   .venv/bin/hammerhead-karoo-mcp-setup "${SETUP_ARGS[@]}"
 fi
 chown root:root /etc/hammerhead-karoo-mcp.env
 chmod 0600 /etc/hammerhead-karoo-mcp.env
 msg_ok "Configured Hammerhead Karoo MCP"

 install -d -m 0755 /usr/local/sbin
 cat <<'EOF' >/usr/local/sbin/hammerhead-karoo-mcp-reconfigure
#!/bin/sh
set -eu
if [ "$(id -u)" -ne 0 ]; then
 echo "hammerhead-karoo-mcp-reconfigure must be run as root" >&2
 exit 1
fi
export UV_PYTHON_INSTALL_DIR="/opt/hammerhead-karoo-mcp-python"
rc-service hammerhead-karoo-mcp stop
restart_service() {
 rc-service hammerhead-karoo-mcp start
}
trap restart_service EXIT
/opt/hammerhead-karoo-mcp/.venv/bin/hammerhead-karoo-mcp-setup \
 --env-file /etc/hammerhead-karoo-mcp.env \
 --data-dir /var/lib/hammerhead-karoo-mcp \
 --port 3001 "$@"
chown root:root /etc/hammerhead-karoo-mcp.env
chmod 0600 /etc/hammerhead-karoo-mcp.env
trap - EXIT
rc-service hammerhead-karoo-mcp start
EOF
 chmod 0755 /usr/local/sbin/hammerhead-karoo-mcp-reconfigure

 msg_info "Creating OpenRC Service"
 cat <<'EOF' >/etc/init.d/hammerhead-karoo-mcp
#!/sbin/openrc-run
name="Hammerhead Karoo MCP"
description="Hammerhead Karoo workout MCP server"
command="/opt/hammerhead-karoo-mcp/.venv/bin/hammerhead-karoo-mcp"
command_user="hammerhead-karoo-mcp:hammerhead-karoo-mcp"
directory="/opt/hammerhead-karoo-mcp"
supervisor="supervise-daemon"
respawn_delay=5
respawn_max=0

start_pre() {
 set -a
 . /etc/hammerhead-karoo-mcp.env
 set +a
 LXC_IP="$(ip -4 -o addr show dev eth0 | awk 'NR == 1 {split($4, address, "/"); print address[1]}')"
 if [ -z "$LXC_IP" ]; then
  eerror "Could not derive the current eth0 IPv4 address"
  return 1
 fi
 export HAMMERHEAD_PUBLIC_BASE_URL="http://${LXC_IP}:${HAMMERHEAD_PORT}"
}

depend() {
 need net
}
EOF
 chmod 0755 /etc/init.d/hammerhead-karoo-mcp
 rc-update add hammerhead-karoo-mcp default
 rc-service hammerhead-karoo-mcp start
 msg_ok "Created OpenRC Service"

 msg_info "Checking Hammerhead Karoo MCP health"
 for _ in $(seq 1 30); do
  if curl -fsS --connect-timeout 2 --max-time 3 http://127.0.0.1:3001/health >/dev/null; then
   break
  fi
  sleep 1
 done
 curl -fsS --connect-timeout 2 --max-time 3 http://127.0.0.1:3001/health >/dev/null
 msg_ok "Hammerhead Karoo MCP is healthy"

 echo -e "${INFO}${YW}MCP endpoint:${CL} ${BGN}http://${LXC_IP}:3001/mcp${CL}"
 echo -e "${INFO}${YW}Health endpoint:${CL} ${BGN}http://${LXC_IP}:3001/health${CL}"
 echo -e "${INFO}${YW}Hammerhead redirect URI:${CL} ${BGN}http://${LXC_IP}:3001/oauth/callback${CL}"
 echo -e "${INFO}${YW}You must register that exact callback in Hammerhead's developer dashboard; the API cannot do this automatically.${CL}"
 echo -e "${INFO}${YW}The generated MCP API key is stored only in /etc/hammerhead-karoo-mcp.env.${CL}"
 echo -e "${INFO}${YW}Reconfigure later as root with: hammerhead-karoo-mcp-reconfigure${CL}"
}

run_os_setup
motd_ssh
customize
cleanup_lxc
