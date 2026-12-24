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

header_info "$APP"
variables
NSAPP="hammerhead-karoo-mcp"
# shellcheck disable=SC2034
var_install="${NSAPP}-install"
color
catch_errors

update_alpine() {
 local app_dir="/opt/hammerhead-karoo-mcp"
 local staging_dir="/opt/hammerhead-karoo-mcp.new"
 local previous_dir="/opt/hammerhead-karoo-mcp.old"
 local config_file="/etc/hammerhead-karoo-mcp.env"
 local config_backup=""
 local swapped=0
 local update_healthy=0

 rollback_update() {
  local message=$1
  rc-service hammerhead-karoo-mcp stop >/dev/null 2>&1 || true
  if [[ -n "$config_backup" && -f "$config_backup" ]]; then
   if ! cp -a "$config_backup" "$config_file"; then
    msg_error "Update failed and the previous configuration could not be restored: $message"
    return 1
   fi
   rm -f "$config_backup" || true
  fi
  if [[ "$swapped" == "1" && -d "$previous_dir" ]]; then
   if ! rm -rf "$app_dir"; then
    msg_error "Update failed and the incomplete installation could not be removed: $message"
    return 1
   fi
   if ! mv "$previous_dir" "$app_dir"; then
    msg_error "Update failed and the previous installation could not be restored: $message"
    return 1
   fi
  fi
  if ! rc-service hammerhead-karoo-mcp start; then
   msg_error "Update failed and the previous Hammerhead Karoo MCP service could not be restarted: $message"
   return 1
  fi
  msg_error "$message; previous installation restored"
  return 1
 }

 msg_info "Preparing Hammerhead Karoo MCP update"
 if ! rm -rf "$staging_dir" || ! mkdir -p "$staging_dir"; then
  msg_error "Could not prepare the update staging directory; existing installation left unchanged"
  return 1
 fi
 if ! curl -fsSL "@@SOURCE_ARCHIVE_URL@@" | tar -xz --strip-components=1 -C "$staging_dir"; then
  msg_error "Could not download the Hammerhead Karoo MCP update; existing installation left unchanged"
  return 1
 fi
 if ! PYTHON_VERSION="3.12" UV_PYTHON_INSTALL_DIR="/opt/hammerhead-karoo-mcp-python" setup_uv; then
  msg_error "Could not prepare Python; existing installation left unchanged"
  return 1
 fi
 export UV_PYTHON_INSTALL_DIR="/opt/hammerhead-karoo-mcp-python"

 msg_info "Installing Hammerhead Karoo MCP update"
 rc-service hammerhead-karoo-mcp stop || return 1
 if ! config_backup="$(mktemp /opt/hammerhead-karoo-mcp.env.update-backup.XXXXXX)" || ! cp -a "$config_file" "$config_backup" || ! rm -rf "$previous_dir"; then
  rc-service hammerhead-karoo-mcp start || true
  if [[ -n "$config_backup" ]]; then rm -f "$config_backup" || true; fi
  msg_error "Could not prepare the update; previous installation left active"
  return 1
 fi
 if ! mv "$app_dir" "$previous_dir"; then
  rc-service hammerhead-karoo-mcp start || true
  rm -f "$config_backup" || true
  msg_error "Could not stage the previous installation; active installation left unchanged"
  return 1
 fi
 swapped=1
 if ! mv "$staging_dir" "$app_dir"; then
  rollback_update "Could not activate the Hammerhead Karoo MCP update"
  return 1
 fi
 if ! cd "$app_dir" || ! $STD uv sync --frozen --no-dev --no-editable --python 3.12 || ! chown -R root:root "$app_dir" "$UV_PYTHON_INSTALL_DIR" || ! find "$app_dir" "$UV_PYTHON_INSTALL_DIR" -type d -exec chmod 0755 {} + || ! find "$app_dir" "$UV_PYTHON_INSTALL_DIR" -type f ! -perm /111 -exec chmod 0644 {} + || ! chown root:root "$config_file" || ! chmod 0600 "$config_file"; then
  rollback_update "Could not install the Hammerhead Karoo MCP update"
  return 1
 fi
 if rc-service hammerhead-karoo-mcp start; then
  for _ in $(seq 1 30); do
  if curl -fsS --connect-timeout 2 --max-time 3 http://127.0.0.1:3001/health >/dev/null; then
   update_healthy=1
    break
   fi
   sleep 1
  done
 fi
 if [[ "$update_healthy" != "1" ]]; then
  rollback_update "Update failed health check"
  return 1
 fi
 if ! rm -rf "$previous_dir"; then
  rm -f "$config_backup" || true
  msg_error "Update is healthy, but the previous installation directory could not be removed"
  return 1
 fi
 if ! rm -f "$config_backup"; then
  msg_error "Update is healthy, but the temporary configuration backup could not be removed"
  return 1
 fi
 msg_ok "Updated Hammerhead Karoo MCP"
}

function update_script() {
 header_info
 check_container_storage
 check_container_resources
 if [[ ! -d /opt/hammerhead-karoo-mcp ]]; then
  msg_error "No Hammerhead Karoo MCP Installation Found!"
  exit 1
 fi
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
