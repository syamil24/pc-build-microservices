"""Incidents written by the health monitor. The chat agent is the only resolver."""

import re

try:
    from .catalog import architecture_brief, service_for_port
except ImportError:
    from catalog import architecture_brief, service_for_port

MAX_ROUNDS = 4

_HEALTH = re.compile(r"^health\s+(\d+)\s+(\S+)$", re.I)
_HOST = re.compile(r"^high-[a-z0-9-]+$", re.I)
_LOG = re.compile(r"^(\S+\.log)\s+(.*)$", re.I)
_EXCEPTION = re.compile(r"([A-Za-z_][\w.]*(?:Exception|Error))")


def incident_is_new(incident, claimed_text):
    if not incident or not incident.get("id"):
        return False
    if claimed_text is None:
        return True
    return str(claimed_text).strip() != str(incident.get("id"))


def incident_status(incident):
    return ((incident or {}).get("status") or "open").strip()


def should_start_heal(incident):
    if not incident or not incident.get("id"):
        return False
    return incident_status(incident) in ("open", "running")


def parse_signal(signal):
    text = (signal or "").strip()
    health = _HEALTH.match(text)
    if health:
        port = int(health.group(1))
        return {
            "kind": "health",
            "port": port,
            "code": health.group(2),
            "service": service_for_port(port),
            "file": "",
            "exception": "",
            "name": "",
        }
    if _HOST.match(text):
        return {
            "kind": "host",
            "port": None,
            "code": "",
            "service": None,
            "file": "",
            "exception": "",
            "name": text.lower(),
        }
    log = _LOG.match(text)
    if log:
        filename = log.group(1)
        found = _EXCEPTION.search(log.group(2) or "")
        exception = found.group(1) if found else (log.group(2) or "").strip()[:80]
        service = filename.split(".", 1)[0]
        return {
            "kind": "log",
            "port": None,
            "code": "",
            "service": service,
            "file": filename,
            "exception": exception,
            "name": "",
        }
    return {
        "kind": "other",
        "port": None,
        "code": "",
        "service": None,
        "file": "",
        "exception": "",
        "name": "",
    }


def skill_key(signal):
    parsed = parse_signal(signal)
    if parsed["kind"] == "health":
        return f"health {parsed['port']} {parsed['code']}"
    if parsed["kind"] == "host":
        return parsed["name"]
    if parsed["kind"] == "log":
        return f"{parsed['file']} {parsed['exception']}".strip()
    return (signal or "").strip()


def service_for_signal(signal):
    return parse_signal(signal).get("service")


def next_turn(user_texts, should_heal):
    """Owner messages are answered before another heal round starts."""
    if user_texts:
        return "chat"
    if should_heal:
        return "heal"
    return "poll"


def next_step(cleared, pending, round_index):
    """What the heal loop does after one round. Tests call this, not the model."""
    if cleared:
        return "clear"
    if pending:
        return "awaiting_approval"
    if round_index >= MAX_ROUNDS:
        return "escalated"
    return "continue"


def incident_prompt(incident, brief="", previous=None):
    parsed = parse_signal(incident.get("signal"))
    target = parsed.get("service") or "no single shop service"
    lines = [
        "The health monitor opened an incident. It does not chat and it did not change anything.",
        f"Incident {incident.get('id')}. Signal: {incident.get('signal')}.",
        f"Health report: {incident.get('report') or 'unknown'}.",
        f"This signal points at {target}.",
        brief or architecture_brief(),
        "Look at the host and that service before you restart anything.",
        "Restart or resize only a shop jar that is down or out of memory.",
        "A saved skill is replayed before this prompt when one matches. Do not restart a different port than the signal.",
        "Then say what you found and what you did.",
    ]
    if previous:
        lines.append(f"Previous round: {previous}")
    return "\n".join(line for line in lines if line)
