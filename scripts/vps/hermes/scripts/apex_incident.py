"""Pre-run gate for the Hermes apex-incidents cron job. Hermes wakes the
agent only when the last line says wakeAgent true. Copy to ~/.hermes/scripts/."""

import json
import time
from pathlib import Path

heal = Path.home() / ".apex-heal"
(heal / "chat.heartbeat").write_text(str(int(time.time())))

open_path = heal / "open.json"
claimed = heal / "incident.claimed"
try:
    incident = json.loads(open_path.read_text())
except (OSError, ValueError):
    incident = None

if not incident or not incident.get("id") or (
    claimed.exists() and claimed.read_text().strip() == str(incident["id"])
):
    print(json.dumps({"wakeAgent": False}))
    raise SystemExit(0)

claimed.write_text(str(incident["id"]))
open_path.replace(heal / "last-incident.json")
print(json.dumps({"wakeAgent": True, "context": {"incident": incident}}))
