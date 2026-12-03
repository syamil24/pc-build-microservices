"""Incidents written by the health monitor. The chat agent is the only resolver."""


def incident_is_new(incident, claimed_text):
    if not incident or not incident.get("id"):
        return False
    if claimed_text is None:
        return True
    return str(claimed_text).strip() != str(incident.get("id"))


def incident_headline(incident, waiting=0):
    """The first Telegram line for an incident: what broke, in words, before any tool runs."""
    signal = incident.get("signal") or "unknown signal"
    detail = (incident.get("detail") or "").strip()
    text = f"Incident {incident.get('id')}: {detail} ({signal})." if detail else f"Incident {incident.get('id')}: {signal}."
    if waiting:
        text += f" {waiting} more waiting after this one."
    return text


def incident_prompt(incident, saved_fix_failed=False):
    text = (
        "The health monitor opened an incident. It does not chat and it did not change anything. "
        f"Incident {incident.get('id')}. Signal: {incident.get('signal')}. "
        f"What it saw: {incident.get('detail') or 'unknown'}. "
        f"Health report: {incident.get('report') or 'unknown'}. "
        "Look at the host and the service this signal points at. Call recall_fix to see what fixed this signal before. "
        "Restart or resize only the service that is down or out of memory. "
        "postgres, redis, kafka, keycloak, minio, and the webapp are not restarted from here, so for those say what the owner should do. "
        "Then say what you found and what you did."
    )
    if saved_fix_failed:
        text += " The saved fix for this signal was just replayed and health did not come back, so do not repeat it as is."
    return text
