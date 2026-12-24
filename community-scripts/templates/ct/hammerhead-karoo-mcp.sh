#!/usr/bin/env bash
_CS_DEFAULT_URL="https://raw.githubusercontent.com/community-scripts/DevScripts/main"
_cs_boot="${COMMUNITY_SCRIPTS_CORE_DIR:-$(dirname "${BASH_SOURCE[0]}")/../../core}/core/build.func"
source "$_cs_boot" 2>/dev/null || source <(curl -fsSL "${COMMUNITY_SCRIPTS_CORE_URL:-https://raw.githubusercontent.com/community-scripts/core/main}/core/build.func")
# Copyright (c) 2021-2026 community-scripts ORG
# Author: Eyup Ciftci
# License: MIT | https://github.com/community-scripts/DevScripts/raw/main/LICENSE
# Source: @@REPOSITORY_URL@@

APP="Hammerhead Karoo MCP"
var_tags="${var_tags:-mcp;fitness;alpine}"
var_cpu="${var_cpu:-1}"
var_ram="${var_ram:-512}"
var_disk="${var_disk:-3}"
var_os="${var_os:-alpine}"
var_version="${var_version:-3.24}"
var_unprivileged="${var_unprivileged:-1}"
var_arm64="${var_arm64:-yes}"
var_testurl="${var_testurl:-@@TEST_URL@@}"
export var_client_id="${var_client_id:-}"
export var_client_secret="${var_client_secret:-}"
# Optional full GitHub commit object ID; otherwise resolve the configured ref once.
export var_karoo_revision="${var_karoo_revision:-}"

header_info "$APP"
variables
NSAPP="hammerhead-karoo-mcp"
# shellcheck disable=SC2034
var_install="${NSAPP}-install"
color
catch_errors

update_alpine() { (
 local app_dir="/opt/hammerhead-karoo-mcp"
 local staging_dir="/opt/hammerhead-karoo-mcp.new"
 local previous_dir="/opt/hammerhead-karoo-mcp.old"
 local lock_dir="${app_dir}.update-lock"
 local python_dir="/opt/hammerhead-karoo-mcp-python"
 local config_file="/etc/hammerhead-karoo-mcp.env"
 local config_mode health_url
 local config_backup=""
 local swapped=0
 local start_attempted=0

 # Keep the lock in this subshell until update, rollback, and cleanup have finished.
 if ! mkdir -m 0700 -- "$lock_dir" 2>/dev/null; then
  msg_error "Cannot acquire the native update lock at $lock_dir. If it is stale, verify no update is running and check recovery files before removing the empty lock with rmdir."
  return 1
 fi
 trap 'rmdir -- "$lock_dir" || msg_error "Could not release the native update lock at $lock_dir"' EXIT

 if [[ ! -d "$app_dir" ]]; then
  msg_error "No Hammerhead Karoo MCP Installation Found!"
  return 1
 fi
 if [[ ! -f "$config_file" || -L "$config_file" || ! -O "$config_file" ]] ||
  ! config_mode="$(stat -c '%a' "$config_file")" || ((8#$config_mode & 0022)); then
  msg_error "The native environment file must be a regular, root-owned file not writable by others: $config_file"
  return 1
 fi
 # Read the same root-managed shell environment as OpenRC without exporting its secrets to the updater.
 if ! health_url="$(
  unset HAMMERHEAD_HOST HAMMERHEAD_PORT HAMMERHEAD_DATA_DIR
  set -a
  source "$config_file" >/dev/null 2>&1 || exit 1
  "$app_dir/.venv/bin/python" -I -S - "$app_dir" "$staging_dir" "$previous_dir" "$python_dir" <<'PY'
import ipaddress
import os
import re
import sys
from pathlib import Path

app = Path(sys.argv[1])
if (app / ".env").exists() and not {"HAMMERHEAD_HOST", "HAMMERHEAD_PORT"} <= os.environ.keys():
    sys.exit("Set HAMMERHEAD_HOST and HAMMERHEAD_PORT in the native environment file before updating")
port = os.environ.get("HAMMERHEAD_PORT", "3001")
if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
    sys.exit("HAMMERHEAD_PORT must be a decimal port between 1 and 65535")
host = os.environ.get("HAMMERHEAD_HOST", "0.0.0.0")
try:
    ip = ipaddress.ip_address(host)
except ValueError:
    label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    if len(host) > 253 or not re.fullmatch(rf"{label}(?:\.{label})*\.?", host) or re.fullmatch(r"[0-9.]+", host):
        sys.exit("HAMMERHEAD_HOST must be an IPv4 address, IPv6 address, or hostname")
else:
    if ip.version == 6:
        if ip.scope_id and not re.fullmatch(r"[A-Za-z0-9_.-]+", ip.scope_id):
            sys.exit("HAMMERHEAD_HOST has an invalid IPv6 scope")
        host = "[::1]" if ip.is_unspecified else f"[{str(ip).replace('%', '%25')}]"
    else:
        host = "127.0.0.1" if ip.is_unspecified else str(ip)

data_dir = Path(os.environ.get("HAMMERHEAD_DATA_DIR", ""))
if not data_dir.is_absolute() or data_dir != data_dir.resolve():
    sys.exit("HAMMERHEAD_DATA_DIR must be an absolute path without symlinks or '..' for native updates")
for path in map(Path, sys.argv[1:]):
    if path.is_symlink():
        sys.exit("Native runtime directories must not be symlinks")
    runtime = path.resolve()
    if data_dir.is_relative_to(runtime) or runtime.is_relative_to(data_dir):
        sys.exit("HAMMERHEAD_DATA_DIR must not overlap any native runtime directory")
print(f"http://{host}:{int(port)}/health")
PY
 )" || [[ -z "$health_url" ]]; then
  msg_error "Cannot verify the native listener and data paths; existing installation left unchanged"
  return 1
 fi

 wait_for_health() {
  local attempt response
  for ((attempt = 0; attempt < 30; attempt++)); do
   if response="$(curl -q -fs --noproxy '*' --globoff --connect-timeout 2 --max-time 3 --max-filesize 1024 -w '\n%{http_code}' "$health_url")" &&
    [[ "$response" == $'{"status":"ok"}\n200' ]]; then
    return 0
   fi
   sleep 1
  done
  return 1
 }

 rollback_update() {
  local message=$1 restore_file=""
  local recovery="Private configuration backup kept at $config_backup"
  if [[ "$start_attempted" == "1" ]] && ! rc-service hammerhead-karoo-mcp stop; then
   msg_error "$message; could not stop the candidate; previous runtime kept at $previous_dir. $recovery"
   return 1
  fi
  if [[ "$swapped" == "1" ]]; then
   if ! rm -rf "$app_dir"; then
    msg_error "$message; incomplete installation could not be removed; previous runtime kept at $previous_dir. $recovery"
    return 1
   fi
   if ! mv "$previous_dir" "$app_dir"; then
    msg_error "$message; could not restore the previous runtime from $previous_dir. $recovery"
    return 1
   fi
   if ! restore_file="$(mktemp "${config_file}.update-restore.XXXXXX")" ||
    ! cat "$config_backup" >"$restore_file" || ! mv -fT "$restore_file" "$config_file"; then
    if [[ -n "$restore_file" ]]; then rm -f "$restore_file" || true; fi
    msg_error "$message; could not restore the previous configuration. $recovery"
    return 1
   fi
  fi
  if ! rc-service hammerhead-karoo-mcp start; then
   msg_error "$message; previous service could not be restarted. $recovery"
   return 1
  fi
  if ! wait_for_health; then
   msg_error "$message; previous service did not pass its health check. $recovery"
   return 1
  fi
  if ! rm -f "$config_backup"; then
   msg_error "$message; previous installation restored and healthy. $recovery"
   return 1
  fi
  msg_error "$message; previous installation restored and healthy"
  return 1
 }

 if [[ -e "$previous_dir" ]]; then
  msg_error "A previous runtime already exists at $previous_dir; recover it or move it aside before updating"
  return 1
 fi
 local source_url="@@SOURCE_ARCHIVE_URL@@"
 local archive_base="${source_url%/*}"
 local app_repo="${archive_base#https://codeload.github.com/}"
 local commit="${var_karoo_revision:-${source_url##*/}}"
 local full_commit='^([0-9a-f]{40}|[0-9a-f]{64})$'
 if [[ -z "${var_karoo_revision:-}" && ! "$commit" =~ $full_commit ]]; then
  if ! commit="$(curl -q -fsSL --proto-redir '=https' --connect-timeout 5 --max-time 30 -H 'Accept: application/vnd.github.sha' \
   "https://api.github.com/repos/${app_repo%/tar.gz}/commits/$commit")"; then
   msg_error "Could not resolve the source ref on GitHub; existing installation left unchanged (or set var_karoo_revision to a full commit ID)"
   return 1
  fi
 fi
 if [[ ! "$commit" =~ $full_commit ]]; then
  msg_error "Expected a full 40- or 64-character lowercase GitHub commit ID; existing installation left unchanged"
  return 1
 fi
 msg_info "Preparing Hammerhead Karoo MCP update"
 if ! rm -rf "$staging_dir" || ! mkdir -p "$staging_dir"; then
  msg_error "Could not prepare the update staging directory; existing installation left unchanged"
  return 1
 fi
 msg_info "Downloading Hammerhead Karoo MCP commit $commit"
 if ! (set -o pipefail; curl -q -fsSL --proto-redir '=https' --connect-timeout 5 --max-time 120 "$archive_base/$commit" | tar -xz --strip-components=1 -C "$staging_dir"); then
  msg_error "Could not download the Hammerhead Karoo MCP update; existing installation left unchanged"
  return 1
 fi
 if ! PYTHON_VERSION="3.12" UV_PYTHON_INSTALL_DIR="$python_dir" setup_uv; then
  msg_error "Could not prepare Python; existing installation left unchanged"
  return 1
 fi
 export UV_PYTHON_INSTALL_DIR="$python_dir"

 msg_info "Installing Hammerhead Karoo MCP update"
 # Write into the private mktemp file; BusyBox cp may recreate it with the source mode.
 if ! config_backup="$(mktemp /opt/hammerhead-karoo-mcp.env.update-backup.XXXXXX)" || ! cat "$config_file" >"$config_backup"; then
  if [[ -n "$config_backup" ]]; then rm -f "$config_backup" || true; fi
  msg_error "Could not back up the native environment; previous installation left unchanged"
  return 1
 fi
 if ! rc-service hammerhead-karoo-mcp stop; then
  rollback_update "Could not stop the previous service" || return 1
 fi
 if ! mv "$app_dir" "$previous_dir"; then
  rollback_update "Could not stage the previous installation" || return 1
 fi
 swapped=1
 if ! mv "$staging_dir" "$app_dir"; then
  rollback_update "Could not activate the Hammerhead Karoo MCP update" || return 1
 fi
 if ! (cd "$app_dir" && $STD uv sync --frozen --no-dev --no-editable --python 3.12 --link-mode copy) ||
  ! chown -hR root:root "$app_dir" "$python_dir" ||
  ! find "$app_dir" "$python_dir" -type d -exec chmod 0755 {} + ||
  ! find "$app_dir" "$python_dir" -type f \( -perm -0100 -o -perm -0010 -o -perm -0001 \) -exec chmod 0755 {} + ||
  ! find "$app_dir" "$python_dir" -type f ! -perm -0100 ! -perm -0010 ! -perm -0001 -exec chmod 0644 {} + ||
  ! chown root:root "$config_file" || ! chmod 0600 "$config_file"; then
  rollback_update "Could not install the Hammerhead Karoo MCP update" || return 1
 fi
 start_attempted=1
 if ! rc-service hammerhead-karoo-mcp start || ! wait_for_health; then
  rollback_update "Update failed to start or pass its health check" || return 1
 fi
 if ! rm -rf "$previous_dir"; then
  msg_error "Update is healthy, but $previous_dir could not be removed. Private configuration backup kept at $config_backup"
  return 1
 fi
 if ! rm -f "$config_backup"; then
  msg_error "Update is healthy, but the temporary configuration backup could not be removed"
  return 1
 fi
 msg_ok "Updated Hammerhead Karoo MCP"
 )
}

function update_script() {
 header_info
 check_container_storage
 check_container_resources
 run_os_update
 exit
}

start
build_container
description

msg_ok "Completed Successfully!\n"
echo -e "${CREATING}${GN}${APP} has been successfully initialized!${CL}"
echo -e "${INFO}${YW}MCP endpoint:${CL} ${BGN}http://${IP}:3001/mcp${CL}"
echo -e "${INFO}${YW}Hammerhead redirect URI:${CL} ${BGN}http://${IP}:3001/oauth/callback${CL}"
echo -e "${INFO}${YW}Change the registered Hammerhead redirect URI to the address above.${CL}"
