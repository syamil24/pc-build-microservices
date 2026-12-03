"""Health monitor loop. It queues incidents for the chat agent and never changes
a service. Standard library only, so it runs on the host python3 without the
chat virtualenv. Run with: python3 -m chat_agent.monitor"""

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .catalog import SERVICES
from .signals import (
    deploy_running,
    enqueue,
    health_findings,
    lag_by_group,
    log_cause,
    open_state,
    process_of_log,
    promote,
    read_new_error_lines,
    registered_ports,
    should_alert,
    signal_key,
    streak,
    stuck_groups,
)

INTERVAL = 15
HOST_STREAK = 4
EUREKA_STREAK = 3
HEARTBEAT_STALE_SECONDS = 180
SKILL_REFRESH_SECONDS = 86400
INFRA = ("postgres", "redis", "kafka", "keycloak", "minio", "webapp")
IGNORED_LOGS = ("run-all",)


def _int_env(name, default):
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


def root_dir():
    return Path(os.environ.get("APEX_ROOT") or Path(__file__).resolve().parents[3])


def heal_dir():
    return Path(os.environ.get("APEX_HEAL_DIR") or (Path.home() / ".apex-heal"))


def skipped():
    return {item.strip() for item in (os.environ.get("APEX_MONITOR_SKIP") or "").split(",") if item.strip()}


def log(text):
    print(f"[{time.strftime('%Y-%m-%dT%H:%M:%S')}] {text}", flush=True)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path, value):
    path = Path(path)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def telegram(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or ""
    chat_id = os.environ.get("TELEGRAM_CHAT_ID") or ""
    if not token or not chat_id:
        log(f"TELEGRAM is not set. {text}")
        return
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text[:4000]}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=15).close()
    except OSError as exc:
        log(f"telegram send failed: {exc}")


def http_get(url, timeout=3, headers=None):
    """Status and body. Status 0 means no HTTP answer at all."""
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (OSError, ValueError):
        return 0, b""


def tcp_open(host, port, timeout=2):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def redis_up(host, port):
    try:
        with socket.create_connection((host, int(port)), timeout=2) as sock:
            sock.settimeout(2)
            sock.sendall(b"PING\r\n")
            return bool(sock.recv(64))
    except (OSError, ValueError):
        return False


def postgres_up(host, port):
    if shutil.which("pg_isready"):
        try:
            result = subprocess.run(
                ["pg_isready", "-h", host, "-p", str(port), "-t", "3"],
                capture_output=True, timeout=10, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        if result.returncode != 3:
            return result.returncode == 0
    return tcp_open(host, port)


def _host_port(value, default_port):
    first = (value or "").split(",")[0].strip()
    host, _, port = first.rpartition(":")
    return (host or "localhost"), (port or str(default_port))


def infra_checks():
    db_host = os.environ.get("DB_HOST") or "localhost"
    db_port = os.environ.get("DB_PORT") or "5432"
    redis_host = os.environ.get("REDIS_HOST") or "localhost"
    redis_port = os.environ.get("REDIS_PORT") or "6379"
    kafka_host, kafka_port = _host_port(os.environ.get("KAFKA_BOOTSTRAP_SERVERS") or "localhost:9092", 9092)
    keycloak = (os.environ.get("KEYCLOAK_URL") or "http://localhost:8180").rstrip("/")
    minio_port = os.environ.get("MINIO_API_PORT") or "9000"
    return {
        "postgres": lambda: postgres_up(db_host, db_port),
        "redis": lambda: redis_up(redis_host, redis_port),
        "kafka": lambda: tcp_open(kafka_host, kafka_port),
        "keycloak": lambda: http_get(f"{keycloak}/realms/master")[0] == 200,
        "minio": lambda: http_get(f"http://127.0.0.1:{minio_port}/minio/health/live")[0] == 200,
        "webapp": lambda: 0 < http_get("http://127.0.0.1:5173/")[0] < 500,
    }


def health_codes():
    def probe(item):
        name, spec = item
        return name, http_get(f"http://127.0.0.1:{spec['port']}/actuator/health")[0]

    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(pool.map(probe, SERVICES.items()))


def eureka_ports():
    status, body = http_get("http://127.0.0.1:8761/eureka/apps", headers={"Accept": "application/json"})
    if status != 200:
        return None
    try:
        return registered_ports(json.loads(body.decode("utf-8", errors="replace")))
    except json.JSONDecodeError:
        return None


def memory_low():
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError:
        return False, None
    values = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        if name in ("MemTotal", "MemAvailable"):
            values[name] = int(rest.split()[0])
    total = values.get("MemTotal") or 0
    if not total:
        return False, None
    available = round(values.get("MemAvailable", 0) / total * 100)
    return available < 10, available


def cpu_high(state):
    try:
        first = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()[1:8]
        numbers = [int(part) for part in first]
    except (OSError, IndexError, ValueError):
        return False, None
    total, idle = sum(numbers), numbers[3]
    previous = state.get("cpuPrev")
    state["cpuPrev"] = [total, idle]
    if not previous or total <= previous[0]:
        return False, None
    busy = round((total - previous[0] - (idle - previous[1])) / (total - previous[0]) * 100)
    return busy > 90, busy


def disk_full(paths, limit):
    found = []
    seen = set()
    for path in paths:
        try:
            device = os.stat(path).st_dev
            stats = os.statvfs(path)
        except (OSError, AttributeError):
            continue
        if device in seen:
            continue
        seen.add(device)
        used = stats.f_blocks - stats.f_bfree
        space = round(used / (used + stats.f_bavail) * 100) if used + stats.f_bavail else 0
        inodes = round((stats.f_files - stats.f_ffree) / stats.f_files * 100) if stats.f_files else 0
        if space >= limit or inodes >= limit:
            found.append((str(path), space, inodes))
    return found


def kafka_home():
    candidates = [os.environ.get("KAFKA_HOME"), Path.home() / ".apex-build" / "kafka"]
    try:
        candidates.extend(Path("/home").glob("*/.apex-build/kafka"))
    except OSError:
        pass
    candidates.append(Path("/root/.apex-build/kafka"))
    for candidate in candidates:
        try:
            if candidate and (Path(candidate) / "libs").is_dir():
                return Path(candidate)
        except OSError:
            continue
    return None


def consumer_lag(root):
    home = kafka_home()
    if not home or not shutil.which("java"):
        return None
    bootstrap = (os.environ.get("KAFKA_BOOTSTRAP_SERVERS") or "localhost:9092").split(",")[0].strip()
    try:
        result = subprocess.run(
            [
                "java", "-Xmx128m",
                f"-Dlog4j.configuration=file:{root / 'scripts' / 'kafka' / 'tools-log4j.properties'}",
                "-cp", str(home / "libs" / "*"),
                "org.apache.kafka.tools.consumer.group.ConsumerGroupCommand",
                "--bootstrap-server", bootstrap, "--describe", "--all-groups",
            ],
            capture_output=True, text=True, timeout=45, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return lag_by_group(result.stdout)


def refresh_skills(root, heal, now):
    """Download the pinned skill files once a day. A body that changed upstream is not applied."""
    stamp = heal / "skills-refreshed"
    last = read_text(stamp)
    if last and last.isdigit() and now - int(last) < SKILL_REFRESH_SECONDS:
        return
    sources = root / "scripts" / "vps" / "skill-sources.txt"
    lines = sources.read_text(encoding="utf-8").splitlines() if sources.exists() else []
    (heal / "imported").mkdir(parents=True, exist_ok=True)
    (heal / "pins").mkdir(parents=True, exist_ok=True)
    for line in lines:
        parts = line.split()
        if len(parts) < 2 or parts[0].startswith("#"):
            continue
        name, url = parts[0], parts[1]
        status, raw = http_get(url, timeout=20)
        # The bash version hashed $(curl ...), which drops trailing newlines. Pins depend on that.
        body = raw.rstrip(b"\n")
        if status != 200 or not body:
            log(f"Could not download {name}")
            continue
        digest = hashlib.sha256(body).hexdigest()
        pin = heal / "pins" / f"{name}.sha"
        if pin.exists() and read_text(pin) != digest:
            telegram(f"Skill {name} changed upstream and was not applied. Merge a pin update to accept it.")
            continue
        (heal / "imported" / f"{name}.md").write_bytes(body)
        pin.write_text(digest, encoding="utf-8")
    stamp.write_text(str(int(now)), encoding="utf-8")


def collect(root, state, now, skip, deploying=False):
    """Findings to queue, every signal present right now, and report lines.
    While a deploy runs only the host and disk are checked, and log lines
    written during the deploy are read and dropped."""
    findings, active, lines = [], set(), []

    def seen(kind, subject, detail):
        key = signal_key(kind, subject, detail)
        active.add(key)
        return key

    def add(key, text, service=""):
        findings.append({"signal": key, "service": service, "detail": text})
        lines.append(text)

    streaks = state.setdefault("streaks", {})

    low, available = memory_low()
    key = seen("host", "memory", "high") if low else None
    if streak(streaks, "host:memory:high", low, HOST_STREAK):
        add(key, f"host memory is low, {available}% available")
    high, busy = cpu_high(state)
    key = seen("host", "cpu", "high") if high else None
    if streak(streaks, "host:cpu:high", high, HOST_STREAK):
        add(key, f"host CPU is at {busy}% for a minute")

    for path, space, inodes in disk_full(["/", str(root)], _int_env("APEX_DISK_PERCENT", 90)):
        add(seen("host", "disk", path), f"disk {path} is {space}% full, inodes {inodes}%")

    if deploying:
        offsets = state.setdefault("offsets", {})
        logs = root / "logs"
        for file in sorted(logs.glob("*.log")) if logs.is_dir() else []:
            read_new_error_lines(file, offsets)
        lines.append("a deploy is running, so services are not checked")
        return findings, active, lines

    down = []
    for name, check in infra_checks().items():
        if name in skip:
            continue
        if not check():
            down.append(name)
            add(seen("infra", name, "down"), f"{name} is down", name)

    codes = health_codes()
    failing = {name: code for name, code in codes.items() if code != 200}
    if "postgres" in down:
        if failing:
            lines.append("not healthy while postgres is down: " + ", ".join(f"{n} {c:03d}" for n, c in failing.items()))
    else:
        for item in health_findings(failing, {name: spec["port"] for name, spec in SERVICES.items()}):
            active.add(item["signal"])
            add(item["signal"], item["detail"], item["service"])

    if "eureka" not in skip and codes.get("discovery-service") == 200:
        ports = eureka_ports()
        if ports is not None:
            for name, spec in SERVICES.items():
                if name == "discovery-service" or codes.get(name) != 200:
                    streaks.pop(f"eureka:{name}", None)
                    continue
                missing = spec["port"] not in ports
                key = seen("eureka", name, "unregistered") if missing else None
                if streak(streaks, f"eureka:{name}", missing, EUREKA_STREAK):
                    add(key, f"{name} is healthy but not registered in Eureka, so the gateway cannot route to it", name)

    offsets = state.setdefault("offsets", {})
    errors = {}
    logs = root / "logs"
    files = sorted(logs.glob("*.log")) if logs.is_dir() else []
    for file in files:
        lines_new = read_new_error_lines(file, offsets)
        process = process_of_log(file.name)
        if lines_new and process not in IGNORED_LOGS:
            errors.setdefault(process, []).extend(lines_new)
    current = {str(file) for file in files}
    for stale in [path for path in offsets if path not in current]:
        offsets.pop(stale)
    if "postgres" not in down:
        for process, batch in errors.items():
            if process in failing or process in down:
                continue
            cause = log_cause(batch)
            service = process if process in SERVICES or process in INFRA else ""
            add(seen("log", process, cause), f"{process} logged {cause}: {batch[-1][-200:]}", service)

    if "kafka-lag" not in skip and "kafka" not in down:
        if now - float(state.get("lagCheckedAt") or 0) >= _int_env("APEX_LAG_EVERY", 300):
            state["lagCheckedAt"] = now
            current_lag = consumer_lag(root)
            if current_lag is not None:
                previous = state.get("lagPrevious") or {}
                stuck = stuck_groups(current_lag, previous, _int_env("APEX_KAFKA_LAG", 1000))
                state["lagPrevious"] = current_lag
                state["lagStuck"] = {group: current_lag[group] for group in stuck}
        for group, lag in (state.get("lagStuck") or {}).items():
            add(seen("kafka-lag", group, "stuck"),
                f"consumer group {group} is {lag} messages behind and not catching up", group)

    return findings, active, lines


def watch_open_incident(heal, state, queue, active, report, now):
    open_path = heal / "open.json"
    incident = load_json(open_path, None)
    if incident is not None and not incident.get("id"):
        incident = None
    if incident is not None:
        if "openedAt" not in incident:
            incident["openedAt"] = now
            write_json(open_path, incident)
        status = open_state(incident, read_text(heal / "incident.claimed"), now)
        if status == "unclaimed" and should_alert(state.setdefault("alerts", {}), f"unclaimed:{incident['id']}", now):
            telegram(
                f"Incident {incident['id']} ({incident.get('signal')}) has waited "
                f"{round((now - incident['openedAt']) / 60)} minutes and apex-chat has not picked it up. "
                f"{incident.get('detail') or ''}".strip()
            )
        elif status == "stale":
            log(f"Incident {incident['id']} was claimed but never closed. Dropping it.")
            open_path.unlink(missing_ok=True)
            incident = None
    if incident is None:
        nxt, dropped = promote(queue, active, now, time.strftime("%Y%m%d%H%M%S"))
        for item in dropped:
            log(f"{item['signal']} cleared before it was handled")
        if nxt:
            nxt["report"] = report
            write_json(open_path, nxt)
            log(f"Incident {nxt['id']}: {nxt['signal']}")
            incident = nxt
    return incident


def watch_chat(heal, state, now):
    beat = read_text(heal / "chat.heartbeat")
    if not beat or not beat.isdigit():
        return
    silent = now - int(beat)
    if silent > HEARTBEAT_STALE_SECONDS and should_alert(state.setdefault("alerts", {}), "chat-silent", now):
        telegram(f"apex-chat has not checked in for {round(silent / 60)} minutes. Incidents are queued but nobody is handling them.")


def cycle(root, heal, state, now):
    skip = skipped()
    deploying = deploy_running(read_text(heal / "deploying"), now)
    findings, active, lines = collect(root, state, now, skip, deploying)
    queue = load_json(heal / "queue.json", [])
    if not isinstance(queue, list):
        queue = []
    current = load_json(heal / "open.json", None)
    cooldowns = state.setdefault("cooldowns", {})
    for item in enqueue(queue, current if isinstance(current, dict) else None, findings, cooldowns, now):
        log(f"Queued {item['signal']}")
    for key in [key for key, at in cooldowns.items() if now - at > 86400]:
        cooldowns.pop(key)
    report = "\n".join(lines) or "everything else is healthy"
    watch_open_incident(heal, state, queue, active, report, now)
    write_json(heal / "queue.json", queue)
    watch_chat(heal, state, now)
    (heal / "monitor.heartbeat").write_text(str(int(now)), encoding="utf-8")


def main():
    root = root_dir()
    heal = heal_dir()
    heal.mkdir(parents=True, exist_ok=True)
    (root / "logs").mkdir(parents=True, exist_ok=True)
    state_path = heal / "monitor-state.json"
    state = load_json(state_path, {})
    if not isinstance(state, dict):
        state = {}
    log("Monitor started")
    while True:
        now = time.time()
        try:
            refresh_skills(root, heal, now)
        except Exception as exc:
            log(f"skill refresh failed: {exc}")
        try:
            cycle(root, heal, state, now)
            write_json(state_path, state)
        except Exception as exc:
            log(f"monitor cycle failed: {exc}")
        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.exit(main())
