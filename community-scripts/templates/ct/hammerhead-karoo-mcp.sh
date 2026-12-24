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
 msg_info "Preparing Hammerhead Karoo MCP update"
 rm -rf /opt/hammerhead-karoo-mcp.new /opt/hammerhead-karoo-mcp.old
 mkdir -p /opt/hammerhead-karoo-mcp.new
 curl -fsSL "@@SOURCE_ARCHIVE_URL@@" | tar -xz --strip-components=1 -C /opt/hammerhead-karoo-mcp.new
 cd /opt/hammerhead-karoo-mcp.new || exit 1
 PYTHON_VERSION="3.12" setup_uv
 $STD uv sync --frozen --no-dev
 chown -R hammerhead-karoo-mcp:hammerhead-karoo-mcp /opt/hammerhead-karoo-mcp.new
 msg_ok "Prepared Hammerhead Karoo MCP update"

 create_backup /etc/hammerhead-karoo-mcp.env /var/lib/hammerhead-karoo-mcp
 msg_info "Installing Hammerhead Karoo MCP update"
 rc-service hammerhead-karoo-mcp stop
 mv /opt/hammerhead-karoo-mcp /opt/hammerhead-karoo-mcp.old
 mv /opt/hammerhead-karoo-mcp.new /opt/hammerhead-karoo-mcp
 restore_backup
 UPDATE_HEALTHY=0
 if rc-service hammerhead-karoo-mcp start; then
  for _ in $(seq 1 30); do
   if curl -fsS http://127.0.0.1:3001/health >/dev/null; then
    UPDATE_HEALTHY=1
    break
   fi
   sleep 1
  done
 fi
 if [[ "$UPDATE_HEALTHY" != "1" ]]; then
  rc-service hammerhead-karoo-mcp stop >/dev/null 2>&1 || true
  rm -rf /opt/hammerhead-karoo-mcp
  mv /opt/hammerhead-karoo-mcp.old /opt/hammerhead-karoo-mcp
  rc-service hammerhead-karoo-mcp start
  msg_error "Update failed health check; restored the previous Hammerhead Karoo MCP version"
  exit 1
 fi
 rm -rf /opt/hammerhead-karoo-mcp.old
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
