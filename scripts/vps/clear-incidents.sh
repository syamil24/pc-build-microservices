#!/usr/bin/env bash
# Drop the incident backlog so apex-chat does not spend tokens working through
# incidents that piled up while it was stopped. Saved fixes, log read positions
# and cooldowns are kept, so a service that is still down is reported again and
# old log lines are not replayed.
#
#   sudo bash scripts/vps/clear-incidents.sh            # clear, leave apex-chat stopped
#   sudo bash scripts/vps/clear-incidents.sh --start    # clear, then start apex-chat
#   sudo bash scripts/vps/clear-incidents.sh --dry-run  # show the backlog only
set -Eeuo pipefail

START=0
DRY=0
for arg in "$@"; do
  case "${arg}" in
    --start) START=1 ;;
    --dry-run) DRY=1 ;;
    *) echo "Unknown option: ${arg}" >&2; exit 2 ;;
  esac
done

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run as root: sudo bash scripts/vps/clear-incidents.sh" >&2
  exit 1
fi

RUNNER_HOME="$(getent passwd github-runner | cut -d: -f6)"
HEAL="${APEX_HEAL_DIR:-${RUNNER_HOME}/.apex-heal}"

python3 - "${HEAL}" <<'PY'
import json
import sys
from pathlib import Path

heal = Path(sys.argv[1])

def load(name):
    path = heal / name
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

def line(item):
    return f"  {item.get('signal')}  {item.get('detail') or ''}".rstrip()

open_incident = load("open.json")
queue = load("queue.json")
queue = queue if isinstance(queue, list) else []
if isinstance(open_incident, dict) and open_incident.get("id"):
    print(f"Open incident {open_incident.get('id')}:")
    print(line(open_incident))
else:
    print("No open incident.")
print(f"Queued: {len(queue)}")
for item in queue:
    if isinstance(item, dict):
        print(line(item))
PY

if [[ "${DRY}" -eq 1 ]]; then
  echo "Dry run. Nothing was changed."
  exit 0
fi

systemctl stop apex-chat
systemctl stop apex-monitor
rm -f "${HEAL}/open.json" "${HEAL}/queue.json"
systemctl start apex-monitor
echo "Backlog cleared. apex-monitor is running."

if [[ "${START}" -eq 1 ]]; then
  systemctl start apex-chat
  echo "apex-chat is running."
else
  echo "apex-chat is still stopped. Start it with: sudo systemctl start apex-chat"
fi
echo "A service that is still down is queued again. The old backlog is not."
