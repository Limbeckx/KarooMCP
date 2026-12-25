#!/usr/bin/env bash
_CS_DEFAULT_URL="https://raw.githubusercontent.com/community-scripts/DevScripts/main"
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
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
 local unit_file="/etc/init.d/hammerhead-karoo-mcp"
 local helper_file="/usr/local/sbin/hammerhead-karoo-mcp-reconfigure"
 local config_mode health_url
 local config_backup=""
 local openrc_backup=""
 local openrc_refresh_attempted=0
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
  local recovery=""
  update_recovery() {
   recovery=""
   if [[ -n "$config_backup" && -e "$config_backup" ]]; then
    recovery="Private configuration backup kept at $config_backup"
   fi
   if [[ -n "$openrc_backup" && -e "$openrc_backup" ]]; then
    if [[ -n "$recovery" ]]; then recovery="$recovery; "; fi
    recovery="$recovery Private OpenRC backup kept at $openrc_backup"
   fi
   recovery="${recovery:-No private backup remains}"
  }
  rollback_error() {
   local error_message=$1
   update_recovery
   msg_error "$error_message; $recovery"
  }
  local stop_failed=0
  if [[ "$start_attempted" == "1" ]] && ! rc-service hammerhead-karoo-mcp stop; then
   stop_failed=1
  fi
  if [[ "$openrc_refresh_attempted" == "1" && -n "$openrc_backup" ]]; then
   local restore_failed=0
   if ! install -d -m 0755 "$(dirname "$unit_file")" "$(dirname "$helper_file")"; then
    restore_failed=1
   fi
   if ! cp -p "$openrc_backup/unit" "$unit_file"; then
    restore_failed=1
   fi
   if ! cp -p "$openrc_backup/helper" "$helper_file"; then
    restore_failed=1
   fi
   if ((restore_failed)); then
    rollback_error "$message; could not restore the previous OpenRC files"
    return 1
   fi
  fi
  if ((stop_failed)); then
   rollback_error "$message; could not stop the candidate; previous runtime kept at $previous_dir"
   return 1
  fi
  if [[ "$swapped" == "1" ]]; then
   if ! rm -rf "$app_dir"; then
    rollback_error "$message; incomplete installation could not be removed; previous runtime kept at $previous_dir"
    return 1
   fi
   if ! mv "$previous_dir" "$app_dir"; then
    rollback_error "$message; could not restore the previous runtime from $previous_dir"
    return 1
   fi
   if ! restore_file="$(mktemp "${config_file}.update-restore.XXXXXX")" ||
    ! cat "$config_backup" >"$restore_file" || ! mv -fT "$restore_file" "$config_file"; then
    if [[ -n "$restore_file" ]]; then rm -f "$restore_file" || true; fi
    rollback_error "$message; could not restore the previous configuration"
    return 1
   fi
  fi
  if ! rc-service hammerhead-karoo-mcp start; then
   rollback_error "$message; previous service could not be restarted"
   return 1
  fi
  if ! wait_for_health; then
   rollback_error "$message; previous service did not pass its health check"
   return 1
  fi
  if ! rm -f "$config_backup"; then
   rollback_error "$message; previous installation restored and healthy but the configuration backup could not be removed"
   return 1
  fi
  if [[ -n "$openrc_backup" ]] && ! rm -rf "$openrc_backup"; then
   rollback_error "$message; previous installation restored and healthy but the OpenRC backup could not be removed"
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
 if ! uv python install 3.12; then
  msg_error "Could not install Python 3.12 for native preflight; existing installation left unchanged"
  return 1
 fi

 # Parse the root-managed environment without executing it or importing the legacy app.
 if [[ ! -f "$staging_dir/native/update_preflight.py" || -L "$staging_dir/native/update_preflight.py" ]]; then
  msg_error "The update archive does not contain the native preflight helper"
  return 1
 fi
 if ! managed_python="$(find "$python_dir" -type f -name 'python3.12' -perm -0100 -print -quit)" ||
  [[ -z "$managed_python" || ! -x "$managed_python" ]]; then
  msg_error "Could not locate the managed Python for native preflight; existing installation left unchanged"
  return 1
 fi
 if ! health_url="$(
  "$managed_python" -I -S "$staging_dir/native/update_preflight.py" "$config_file" "$app_dir" "$staging_dir" "$previous_dir" "$python_dir" "$lock_dir"
 )" || [[ -z "$health_url" ]]; then
  msg_error "Cannot verify the native listener and data paths; existing installation left unchanged"
  return 1
 fi

 msg_info "Installing Hammerhead Karoo MCP update"
 # Write into the private mktemp file; BusyBox cp may recreate it with the source mode.
 if ! config_backup="$(mktemp /opt/hammerhead-karoo-mcp.env.update-backup.XXXXXX)" || ! cat "$config_file" >"$config_backup"; then
  if [[ -n "$config_backup" ]]; then rm -f "$config_backup" || true; fi
  msg_error "Could not back up the native environment; previous installation left unchanged"
  return 1
 fi
 if [[ ! -f "$unit_file" || ! -f "$helper_file" || -L "$unit_file" || -L "$helper_file" ]]; then
  rm -f "$config_backup" || true
  msg_error "The existing native OpenRC files must be regular files; previous installation left unchanged"
  return 1
 fi
 if ! openrc_backup="$(mktemp -d /opt/hammerhead-karoo-mcp.openrc-backup.XXXXXX)" ||
  ! cp -p "$unit_file" "$openrc_backup/unit" ||
  ! cp -p "$helper_file" "$openrc_backup/helper"; then
  if [[ -n "$openrc_backup" ]]; then rm -rf "$openrc_backup" || true; fi
  rm -f "$config_backup" || true
  msg_error "Could not back up the native OpenRC files; previous installation left unchanged"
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
 if [[ ! -f "$app_dir/native/openrc/hammerhead-karoo-mcp" || ! -f "$app_dir/native/openrc/hammerhead-karoo-mcp-reconfigure" ||
  -L "$app_dir/native/openrc/hammerhead-karoo-mcp" || -L "$app_dir/native/openrc/hammerhead-karoo-mcp-reconfigure" ]]; then
  rollback_update "The update archive does not contain both canonical OpenRC files" || return 1
 fi
 if ! install -d -m 0755 "$(dirname "$unit_file")" "$(dirname "$helper_file")"; then
  rollback_update "Could not prepare the native OpenRC directories" || return 1
 fi
 openrc_refresh_attempted=1
 if ! install -m 0755 "$app_dir/native/openrc/hammerhead-karoo-mcp" "$unit_file" ||
  ! install -m 0755 "$app_dir/native/openrc/hammerhead-karoo-mcp-reconfigure" "$helper_file"; then
  rollback_update "Could not refresh the native OpenRC files" || return 1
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
 if [[ -n "$openrc_backup" ]] && ! rm -rf "$openrc_backup"; then
  msg_error "Update is healthy, but the temporary OpenRC backup could not be removed"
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
