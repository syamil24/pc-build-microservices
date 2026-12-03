#!/usr/bin/env bash
# Watches the host, disk, infrastructure, service health, Eureka, Kafka lag, and logs.
# It queues incidents and does not answer chat. scripts/vps/chat-agent.sh resolves the open incident.
# The checks live in scripts/vps/chat_agent/monitor.py and need only the host python3.
set -Eeuo pipefail
source "$(dirname "$0")/common.sh"
ROOT="$(vps_root)"
cd "${ROOT}"
vps_load_env "${ROOT}"
if [[ -z "${HOME:-}" ]]; then
  HOME="$(getent passwd "$(id -un)" | cut -d: -f6)"
  export HOME
fi
HEAL="${HOME}/.apex-heal"
mkdir -p "${HEAL}/imported" "${HEAL}/pins" "${ROOT}/logs"
export APEX_ROOT="${ROOT}"
export APEX_HEAL_DIR="${HEAL}"
export PYTHONPATH="${ROOT}/scripts/vps${PYTHONPATH:+:${PYTHONPATH}}"
exec python3 -u -m chat_agent.monitor
