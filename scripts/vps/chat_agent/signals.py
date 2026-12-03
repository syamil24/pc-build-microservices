"""Monitor signal names and the incident queue rules. No host access here, so
the rules are testable on any machine.

A signal is `kind:subject:detail`, for example `health:payment-2:000`,
`infra:postgres:down`, or `log:order-service:NullPointerException`. The same
failure always produces the same signal, which is what a saved fix is keyed on."""

import re

COOLDOWN_SECONDS = 600
QUEUE_LIMIT = 20
UNCLAIMED_ALERT_SECONDS = 300
STALE_CLAIM_SECONDS = 1800
ALERT_EVERY_SECONDS = 1800
EVENT_KINDS = ("log",)

ERROR_LINE = re.compile(r"ERROR|Exception|OutOfMemoryError")
EXCEPTION_NAME = re.compile(r"\b(?:[A-Za-z_$][\w$]*\.)*([A-Z][\w$]*(?:Exception|Error))\b")


def signal_key(kind, subject, detail):
    return f"{kind}:{subject}:{detail}"


def kind_of(signal):
    return str(signal or "").split(":", 1)[0]


def subject_of(signal):
    parts = str(signal or "").split(":")
    return parts[1] if len(parts) > 2 else ""


def process_of_log(file_name):
    for suffix in (".err.log", ".log"):
        if file_name.endswith(suffix):
            return file_name[: -len(suffix)]
    return file_name


def log_cause(lines):
    """One cause per batch: OutOfMemoryError wins, then the first exception class, else ERROR."""
    names = [match.group(1) for line in lines for match in EXCEPTION_NAME.finditer(line)]
    if "OutOfMemoryError" in names:
        return "OutOfMemoryError"
    return names[0] if names else "ERROR"


def read_new_error_lines(path, offsets, limit=262144):
    """Error lines appended since the last read. A file seen for the first time
    starts at its end, a shorter file was rotated, and a half-written last line
    waits for the next read."""
    key = str(path)
    try:
        size = path.stat().st_size
    except OSError:
        return []
    if key not in offsets:
        offsets[key] = size
        return []
    start = offsets[key]
    if size < start:
        start = 0
    if size == start:
        return []
    start = max(start, size - limit)
    with path.open("rb") as handle:
        handle.seek(start)
        data = handle.read(size - start)
    end = data.rfind(b"\n")
    if end < 0:
        offsets[key] = start
        return []
    offsets[key] = start + end + 1
    text = data[: end + 1].decode("utf-8", errors="replace")
    return [line for line in text.splitlines() if ERROR_LINE.search(line)]


def health_findings(failing, ports, outage_size=5):
    """One finding per unhealthy service, or a single shop-wide finding when
    so many fail together that restarting them one by one would be wrong."""
    if len(failing) >= outage_size:
        names = ", ".join(f"{name} {code:03d}" for name, code in failing.items())
        return [{"signal": signal_key("health", "shop", "down"), "service": "", "detail": f"{len(failing)} services are unhealthy: {names}"}]
    return [
        {
            "signal": signal_key("health", name, f"{code:03d}"),
            "service": name,
            "detail": f"{name} health on port {ports[name]} returned {code:03d}",
        }
        for name, code in failing.items()
    ]


def deploy_running(stamp_text, now, limit=1800):
    """A deploy marker younger than the limit. An old marker is a deploy that died without cleaning up."""
    try:
        started = int(str(stamp_text).strip())
    except (TypeError, ValueError):
        return False
    return now - started < limit


def streak(counts, key, hit, needed):
    counts[key] = counts.get(key, 0) + 1 if hit else 0
    return counts[key] >= needed


def enqueue(queue, open_incident, findings, cooldowns, now):
    """Queue findings that are not already queued or open and are past their cooldown."""
    pending = {item.get("signal") for item in queue}
    if open_incident:
        pending.add(open_incident.get("signal"))
    added = []
    for finding in findings:
        key = finding["signal"]
        last = cooldowns.get(key)
        if key in pending or (last is not None and now - last < COOLDOWN_SECONDS):
            continue
        cooldowns[key] = now
        item = dict(finding, queuedAt=now)
        queue.append(item)
        pending.add(key)
        added.append(item)
    del queue[:-QUEUE_LIMIT]
    return added


def promote(queue, active, now, incident_id):
    """Pop the next queued finding that still applies. A log error is an event
    and stays valid once seen; any other signal must still be present."""
    dropped = []
    while queue:
        item = queue.pop(0)
        if kind_of(item.get("signal")) in EVENT_KINDS or item.get("signal") in active:
            return dict(item, id=incident_id, openedAt=now), dropped
        dropped.append(item)
    return None, dropped


def open_state(incident, claimed_id, now):
    """`unclaimed` when the chat agent has not picked it up in time, `stale`
    when a claimed incident was never closed, otherwise `ok`."""
    opened = incident.get("openedAt")
    age = now - float(now if opened is None else opened)
    claimed = claimed_id is not None and str(claimed_id).strip() == str(incident.get("id"))
    if not claimed and age >= UNCLAIMED_ALERT_SECONDS:
        return "unclaimed"
    if claimed and age >= STALE_CLAIM_SECONDS:
        return "stale"
    return "ok"


def should_alert(alerts, key, now, every=ALERT_EVERY_SECONDS):
    last = alerts.get(key)
    if last is not None and now - last < every:
        return False
    alerts[key] = now
    return True


def registered_ports(payload):
    """Ports of the instances Eureka lists as UP."""
    apps = ((payload or {}).get("applications") or {}).get("application") or []
    if isinstance(apps, dict):
        apps = [apps]
    ports = set()
    for app in apps:
        instances = app.get("instance") or []
        if isinstance(instances, dict):
            instances = [instances]
        for instance in instances:
            if str(instance.get("status") or "").upper() != "UP":
                continue
            port = instance.get("port")
            value = port.get("$") if isinstance(port, dict) else port
            try:
                ports.add(int(value))
            except (TypeError, ValueError):
                continue
    return ports


def lag_by_group(text):
    """Total lag per group from `kafka-consumer-groups --describe --all-groups`."""
    totals = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 6:
            continue
        try:
            lag = int(parts[5])
        except ValueError:
            continue
        totals[parts[0]] = totals.get(parts[0], 0) + lag
    return totals


def stuck_groups(current, previous, threshold):
    """Groups at or over the threshold whose lag did not shrink since the last check."""
    return sorted(
        group for group, lag in current.items()
        if lag >= threshold and group in previous and lag >= previous[group]
    )
