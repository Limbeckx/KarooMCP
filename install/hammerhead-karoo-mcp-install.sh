#!/usr/bin/env bash

# Copyright (c) 2021-2026 community-scripts ORG
# Author: Eyup Ciftci
# License: Apache-2.0 | https://github.com/Limbeckx/KarooMCP/raw/main/LICENSE
# Source: https://github.com/Limbeckx/KarooMCP

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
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

 local source_url="https://codeload.github.com/Limbeckx/KarooMCP/tar.gz/main"
 local archive_base="${source_url%/*}"
 local app_repo="${archive_base#https://codeload.github.com/}"
 local commit="${var_karoo_revision:-${source_url##*/}}"
 local full_commit='^([0-9a-f]{40}|[0-9a-f]{64})$'
 if [[ -z "${var_karoo_revision:-}" && ! "$commit" =~ $full_commit ]]; then
  if ! commit="$(curl -q -fsSL --proto-redir '=https' --connect-timeout 5 --max-time 30 -H 'Accept: application/vnd.github.sha' \
   "https://api.github.com/repos/${app_repo%/tar.gz}/commits/$commit")"; then
   msg_error "Could not resolve the source ref on GitHub (or set var_karoo_revision to a full commit ID)"
   return 1
  fi
 fi
 if [[ ! "$commit" =~ $full_commit ]]; then
  msg_error "Expected a full 40- or 64-character lowercase GitHub commit ID"
  return 1
 fi
 msg_info "Installing Hammerhead Karoo MCP commit $commit"
 mkdir -p /opt/hammerhead-karoo-mcp
 if ! (set -o pipefail; curl -q -fsSL --proto-redir '=https' --connect-timeout 5 --max-time 120 "$archive_base/$commit" | tar -xz --strip-components=1 -C /opt/hammerhead-karoo-mcp); then
  msg_error "Could not download the Hammerhead Karoo MCP archive"
  return 1
 fi
 cd /opt/hammerhead-karoo-mcp || exit 1
 $STD uv sync --frozen --no-dev --no-editable --python 3.12 --link-mode copy
 addgroup -S hammerhead-karoo-mcp
 adduser -S -D -H -h /var/lib/hammerhead-karoo-mcp -s /sbin/nologin -G hammerhead-karoo-mcp hammerhead-karoo-mcp
 install -d -o hammerhead-karoo-mcp -g hammerhead-karoo-mcp -m 0700 /var/lib/hammerhead-karoo-mcp
 chmod 0700 /var/lib/hammerhead-karoo-mcp
 chown -hR root:root /opt/hammerhead-karoo-mcp "$UV_PYTHON_INSTALL_DIR"
 find /opt/hammerhead-karoo-mcp "$UV_PYTHON_INSTALL_DIR" -type d -exec chmod 0755 {} +
 find /opt/hammerhead-karoo-mcp "$UV_PYTHON_INSTALL_DIR" -type f \( -perm -0100 -o -perm -0010 -o -perm -0001 \) -exec chmod 0755 {} +
 find /opt/hammerhead-karoo-mcp "$UV_PYTHON_INSTALL_DIR" -type f ! -perm -0100 ! -perm -0010 ! -perm -0001 -exec chmod 0644 {} +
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
env_file=/etc/hammerhead-karoo-mcp.env
setup_cli=/opt/hammerhead-karoo-mcp/.venv/bin/hammerhead-karoo-mcp-setup
data_dir="$(
 "${setup_cli%/*}/python" -I - "$env_file" "$@" <<'PY'
import os
import pwd
import stat
import sys
from pathlib import Path

from hammerhead_karoo_mcp.setup import SetupError, _parser, _read_environment

env_file = Path(sys.argv[1])
environment = dict(os.environ)
args = _parser(environment, fixed_env_format="shell").parse_args(["--env-file", sys.argv[1], *sys.argv[2:]])
if args.env_file != env_file:
    sys.exit("Native reconfigure does not allow overriding the fixed --env-file")
try:
    _, previous = _read_environment(env_file, env_format=args.env_format)
except SetupError as exc:
    sys.exit(f"Setup failed: {exc}")
data_dir = args.data_dir or Path((previous | environment).get("HAMMERHEAD_DATA_DIR", "/var/lib/hammerhead-karoo-mcp"))
error = ("HAMMERHEAD_DATA_DIR must be a pre-created absolute directory without symlinks or '..', "
         "owned by hammerhead-karoo-mcp with mode 0700 and accessible to that account")
try:
    if not data_dir.is_absolute() or str(data_dir).splitlines() != [str(data_dir)] or data_dir != data_dir.resolve(strict=True):
        sys.exit(error)
    for suffix in ("", ".new", ".old", "-python", ".update-lock"):
        runtime = Path("/opt/hammerhead-karoo-mcp" + suffix).resolve()
        if data_dir.is_relative_to(runtime) or runtime.is_relative_to(data_dir):
            sys.exit("HAMMERHEAD_DATA_DIR must not overlap any native runtime directory or update lock")
    owner = pwd.getpwnam("hammerhead-karoo-mcp")
    info = data_dir.stat()
    if info.st_uid != owner.pw_uid or not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700:
        sys.exit(error)
    # Drop privileges in this probe only so the kernel checks parent traversal and directory access.
    os.initgroups(owner.pw_name, owner.pw_gid)
    os.setgid(owner.pw_gid)
    os.setuid(owner.pw_uid)
    if not os.access(data_dir, os.R_OK | os.W_OK | os.X_OK):
        sys.exit(error)
except (KeyError, OSError, RuntimeError, ValueError):
    sys.exit(error)
print(data_dir)
PY
)"
case "$data_dir" in
 /*) ;;
 *) printf '%s\n' "$data_dir"; exit 0 ;; # argparse help
esac
unset HAMMERHEAD_DATA_DIR
rc-service hammerhead-karoo-mcp stop
restart_service() {
 status=$?
 trap - EXIT
 if [ "$status" -eq 3 ]; then
  printf '%s\n' "Setup rollback is incomplete; the service was left stopped. Restore the reported private recovery backup before retrying." >&2
  exit "$status"
 fi
 rc-service hammerhead-karoo-mcp start
}
trap restart_service EXIT
# Pin the validated path for setup without passing it to OpenRC.
HAMMERHEAD_DATA_DIR="$data_dir" PYTHONHOME= PYTHONPATH= PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1 \
 "$setup_cli" --env-file "$env_file" --env-format shell "$@"
chown root:root "$env_file"
chmod 0600 "$env_file"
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
 . /etc/hammerhead-karoo-mcp.env || return 1
 set +a
 public_port="${HAMMERHEAD_PORT:-3001}"
 case "${HAMMERHEAD_PUBLIC_BASE_URL_AUTO-}" in
  0) return 0 ;;
  1) ;;
  '')
   # Old setup generated exactly http://<non-loopback IPv4>:<configured port>.
   case "${HAMMERHEAD_PUBLIC_BASE_URL:-}" in
    "") ;;
    http://*:"$public_port")
     legacy_ip="${HAMMERHEAD_PUBLIC_BASE_URL#http://}"
     if ! printf '%s\n' "${legacy_ip%:*}" | awk -F. '
       NF != 4 || $1 == 127 || $0 == "0.0.0.0" { exit 1 }
       { for (i = 1; i <= 4; i++)
           if ($i !~ /^[0-9]+$/ || $i ~ /^0[0-9]/ || $i > 255) exit 1 }
       END { if (NR != 1) exit 1 }'; then
      return 0
     fi
     ;;
    *) return 0 ;;
   esac
   ;;
  *) eerror "HAMMERHEAD_PUBLIC_BASE_URL_AUTO must be 0 or 1"; return 1 ;;
 esac
 LXC_IP="$(ip -4 -o addr show dev eth0 | awk 'NR == 1 {split($4, address, "/"); print address[1]}')"
 if [ -z "$LXC_IP" ]; then
  eerror "Could not derive the current eth0 IPv4 address"
  return 1
 fi
 export HAMMERHEAD_PUBLIC_BASE_URL="http://${LXC_IP}:${public_port}"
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
