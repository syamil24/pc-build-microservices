#!/usr/bin/env bash
# Watches health and logs. It records an incident and does not send or answer chat.
# scripts/vps/chat-agent.sh resolves the open incident.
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
PORTS=(8080 8081 8082 8083 8084 8085 8086 8087 8088 8761)
HIGH=0

refresh_skills() {
  local now file name url body hash pin
  now="$(date +%s)"
  file="${HEAL}/skills-refreshed"
  if [[ -f "${file}" ]] && [[ $((now - $(cat "${file}"))) -lt 86400 ]]; then
    return 0
  fi
  while read -r name url; do
    [[ -z "${name}" || "${name}" == \#* ]] && continue
    body="$(curl -fsSL "${url}" || true)"
    if [[ -z "${body}" ]]; then
      vps_log "Could not download ${name}"
      continue
    fi
    hash="$(printf '%s' "${body}" | sha256sum | awk '{print $1}')"
    pin="${HEAL}/pins/${name}.sha"
    if [[ -f "${pin}" && "$(cat "${pin}")" != "${hash}" ]]; then
      vps_telegram "Skill ${name} changed upstream and was not applied. Merge a pin update to accept it."
      continue
    fi
    printf '%s' "${body}" > "${HEAL}/imported/${name}.md"
    printf '%s' "${hash}" > "${pin}"
  done < "${ROOT}/scripts/vps/skill-sources.txt"
  printf '%s' "${now}" > "${file}"
}

host_pressure() {
  local mem="ok" cpu="ok"
  if [[ -r /proc/meminfo ]]; then
    mem="$(awk '/MemTotal/{t=$2} /MemAvailable/{a=$2} END {if (t>0 && a/t < 0.10) print "high-memory"; else print "ok"}' /proc/meminfo)"
  fi
  if [[ -r /proc/stat ]]; then
    local line idle total prev
    line="$(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8, $5}' /proc/stat)"
    if [[ -f "${HEAL}/cpu.prev" ]]; then
      prev="$(cat "${HEAL}/cpu.prev")"
      cpu="$(awk -v a="${prev}" -v b="${line}" 'BEGIN {split(a,x," "); split(b,y," "); d=y[1]-x[1]; i=y[2]-x[2]; if (d>0 && (d-i)/d > 0.90) print "high-cpu"; else print "ok"}')"
    fi
    printf '%s' "${line}" > "${HEAL}/cpu.prev"
  fi
  if [[ "${mem}" != ok ]]; then echo "${mem}"; return; fi
  if [[ "${cpu}" != ok ]]; then echo "${cpu}"; return; fi
  echo ok
}

health_report() {
  local port code
  for port in "${PORTS[@]}"; do
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "http://127.0.0.1:${port}/actuator/health" || true)"
    if [[ "${code}" != "200" ]]; then
      echo "health ${port} ${code}"
      return
    fi
  done
  echo ok
}

log_signal() {
  local file line
  [[ -d "${ROOT}/logs" ]] || { echo ok; return; }
  while IFS= read -r file; do
    [[ -z "${file}" ]] && continue
    line="$(grep -E 'ERROR|Exception|OutOfMemoryError' "${file}" | tail -n 1 || true)"
    if [[ -n "${line}" ]]; then
      echo "$(basename "${file}") ${line}"
      return
    fi
  done < <(find "${ROOT}/logs" -maxdepth 1 -type f \( -name '*.log' -o -name '*.err.log' \) -mmin -1 2>/dev/null || true)
  echo ok
}

open_incident() {
  local signal="$1"
  local key id report
  if [[ -f "${HEAL}/open.json" ]] && node -e 'const fs=require("fs"); let s=""; try { s=JSON.parse(fs.readFileSync(process.argv[1],"utf8")).status||"" } catch (e) {} process.exit(s==="running"||s==="awaiting_approval"?0:1)' "${HEAL}/open.json"; then
    return 0
  fi
  key="$(printf '%s' "${signal}" | sha256sum | awk '{print $1}')"
  if [[ -f "${HEAL}/cooldown/${key}" ]]; then
    local then now
    then="$(cat "${HEAL}/cooldown/${key}")"
    now="$(date +%s)"
    if [[ $((now - then)) -lt 600 ]]; then
      return 0
    fi
  fi
  mkdir -p "${HEAL}/cooldown"
  date +%s > "${HEAL}/cooldown/${key}"
  id="$(date +%Y%m%d%H%M%S)"
  report="$(health_report)"
  node -e 'const fs=require("fs"); fs.writeFileSync(process.argv[1], JSON.stringify({id:process.argv[2], signal:process.argv[3], report:process.argv[4], service:"", status:"open"}))' \
    "${HEAL}/open.json" "${id}" "${signal}" "${report}"
  vps_log "Incident ${id}: ${signal}"
}

while true; do
  refresh_skills
  signal="$(host_pressure)"
  if [[ "${signal}" == ok ]]; then
    signal="$(health_report)"
  fi
  if [[ "${signal}" == ok ]]; then
    signal="$(log_signal)"
  fi
  if [[ "${signal}" != ok ]]; then
    if [[ "${signal}" == high-* ]]; then
      HIGH=$((HIGH + 1))
    else
      HIGH=0
    fi
    if [[ "${signal}" != high-* || "${HIGH}" -ge 4 ]]; then
      open_incident "${signal}"
      HIGH=0
    fi
  else
    HIGH=0
  fi
  sleep 15
done
