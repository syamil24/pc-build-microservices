"""Read-only host and service snapshots. No shell string is accepted from the model."""

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    from .catalog import port_of, resolve
    from .incidents import parse_signal
except ImportError:
    from catalog import port_of, resolve
    from incidents import parse_signal


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def cpu_percent():
    def sample():
        parts = _read("/proc/stat").splitlines()[0].split()[1:]
        numbers = [int(part) for part in parts]
        idle = numbers[3] + (numbers[4] if len(numbers) > 4 else 0)
        return sum(numbers), idle

    try:
        total_a, idle_a = sample()
        time.sleep(0.3)
        total_b, idle_b = sample()
    except (OSError, IndexError, ValueError):
        return None
    total = total_b - total_a
    idle = idle_b - idle_a
    if total <= 0:
        return None
    return round((total - idle) / total * 100)


def memory():
    text = _read("/proc/meminfo")
    if not text:
        return None

    def pick(name):
        match = re.search(rf"{name}:\s+(\d+)", text)
        return int(match.group(1)) if match else 0

    total = pick("MemTotal")
    available = pick("MemAvailable")
    if not total:
        return None
    used = max(total - available, 0)
    return {
        "totalMb": round(total / 1024),
        "usedMb": round(used / 1024),
        "availableMb": round(available / 1024),
        "usedPercent": round(used / total * 100),
    }


def load_average():
    text = _read("/proc/loadavg")
    if not text:
        return None
    parts = text.split()
    if len(parts) < 3:
        return None
    return {"one": parts[0], "five": parts[1], "fifteen": parts[2]}


def disk(path):
    try:
        out = subprocess.check_output(["df", "-B1", str(path)], text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = [line for line in out.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    parts = lines[-1].split()
    if len(parts) < 5:
        return None
    try:
        total, used, avail = int(parts[1]), int(parts[2]), int(parts[3])
    except ValueError:
        return None
    return {
        "path": str(path),
        "totalMb": round(total / (1024 * 1024)),
        "usedMb": round(used / (1024 * 1024)),
        "availableMb": round(avail / (1024 * 1024)),
        "usedPercent": parts[4],
    }


def java_processes():
    try:
        out = subprocess.check_output(["ps", "-eo", "pid,pcpu,rss,args"], text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in out.splitlines()[1:]:
        if "LOG_NAME=" not in line:
            continue
        match = re.search(r"LOG_NAME=([A-Za-z0-9_-]+)", line)
        if not match:
            continue
        bits = line.split(None, 3)
        if len(bits) < 3:
            continue
        try:
            rss_kb = int(bits[2])
            cpu = float(bits[1])
        except ValueError:
            continue
        found.append({
            "name": match.group(1),
            "pid": bits[0],
            "cpuPercent": cpu,
            "rssMb": round(rss_kb / 1024),
        })
    return found


def host_pressure_label():
    """Same thresholds as monitor.sh host_pressure: memory under 10 percent free, or CPU over 90 percent."""
    text = _read("/proc/meminfo")
    total = available = 0
    if text:
        total_match = re.search(r"MemTotal:\s+(\d+)", text)
        available_match = re.search(r"MemAvailable:\s+(\d+)", text)
        total = int(total_match.group(1)) if total_match else 0
        available = int(available_match.group(1)) if available_match else 0
    if total and available / total < 0.10:
        return "high-memory"
    cpu = cpu_percent()
    if cpu is not None and cpu > 90:
        return "high-cpu"
    return "ok"


def os_summary():
    pretty = "unknown"
    for line in _read("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            pretty = line.split("=", 1)[1].strip().strip('"')
            break
    try:
        kernel = subprocess.check_output(["uname", "-sr"], text=True, timeout=3).strip()
    except (OSError, subprocess.SubprocessError):
        kernel = ""
    return f"{pretty}; {kernel}" if kernel else pretty


def all_mounts():
    try:
        out = subprocess.check_output(["df", "-B1"], text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    rows = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 6:
            continue
        try:
            total, used, percent, mount = int(parts[-5]), int(parts[-4]), parts[-2], parts[-1]
        except ValueError:
            continue
        rows.append(f"{mount} {round(used / (1024 * 1024))} MB of {round(total / (1024 * 1024))} MB ({percent})")
        if len(rows) >= 12:
            break
    return "; ".join(rows) if rows else "unavailable"


def directory_report(path):
    target = Path(path)
    if not target.exists():
        return f"{target} missing"
    try:
        result = subprocess.run(
            ["du", "-x", "--max-depth=1", "-BM", str(target)],
            text=True,
            capture_output=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return f"{target} unavailable"
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    if not lines:
        return f"{target} unavailable"
    return "; ".join(lines[:6])


def runtime_version(name, args):
    try:
        result = subprocess.run([name, *args], text=True, capture_output=True, timeout=8, check=False)
    except (OSError, subprocess.SubprocessError):
        return f"{name} not installed"
    text = ((result.stdout or "") + "\n" + (result.stderr or "")).strip()
    if not text:
        return f"{name} not installed"
    return text.splitlines()[0][:160]


def runtime_report():
    checks = (
        ("java", ["-version"]),
        ("mvn", ["-version"]),
        ("node", ["-v"]),
        ("python3", ["--version"]),
        ("git", ["--version"]),
        ("docker", ["--version"]),
        ("caddy", ["version"]),
    )
    return "; ".join(f"{name}: {runtime_version(name, args)}" for name, args in checks)


def listening_ports():
    try:
        result = subprocess.run(["ss", "-H", "-lnt"], text=True, capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    ports = []
    for line in (result.stdout or "").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        port = parts[3].rsplit(":", 1)[-1]
        if port.isdigit() and port not in ports:
            ports.append(port)
        if len(ports) >= 40:
            break
    return ", ".join(ports) if ports else "none"


def log_exception_active(root, filename, exception):
    """A log incident is still active when that file was touched in the last minute
    and one of its latest lines still contains the exception class."""
    name = Path(filename or "").name
    if not name or name != filename or not exception:
        return False
    path = Path(root) / "logs" / name
    if not path.is_file():
        return False
    try:
        if time.time() - path.stat().st_mtime > 60:
            return False
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-50:]
    except OSError:
        return False
    return any(exception in line for line in lines)


def signal_is_clear(signal, root):
    parsed = parse_signal(signal)
    if parsed["kind"] == "health":
        return bool(parsed["port"]) and health_up(parsed["port"])
    if parsed["kind"] == "host":
        pressure = host_pressure_label()
        if parsed["name"] == "high-memory":
            return pressure != "high-memory"
        if parsed["name"] == "high-cpu":
            return pressure != "high-cpu"
        return pressure == "ok"
    if parsed["kind"] == "log":
        return not log_exception_active(root, parsed["file"], parsed["exception"])
    return False


def observe_host(root):
    ram = memory()
    ram_text = "unavailable"
    if ram:
        ram_text = f"{ram['usedMb']} MB of {ram['totalMb']} MB ({ram['usedPercent']}% used)"
    load = load_average()
    load_text = "unavailable" if not load else f"{load['one']} {load['five']} {load['fifteen']}"
    cpu = cpu_percent()
    disks = all_mounts()
    home = Path.home()
    heal = Path(os.environ.get("APEX_HEAL_DIR") or (home / ".apex-heal"))
    directories = [directory_report(path) for path in (root, Path(root) / "logs", heal, home / ".apex-build")]
    procs = java_processes()
    proc_text = "none"
    if procs:
        proc_text = "; ".join(
            f"{item['name']} pid {item['pid']} cpu {item['cpuPercent']}% rss {item['rssMb']} MB"
            for item in procs
        )
    return "\n".join([
        f"OS {os_summary()}.",
        f"CPU {cpu if cpu is not None else 'unavailable'}%.",
        f"Load {load_text}.",
        f"Memory {ram_text}.",
        f"Disks {disks}.",
        f"Directories {'; '.join(directories)}.",
        f"Runtimes {runtime_report()}.",
        f"Listening {listening_ports()}.",
        f"Java processes: {proc_text}.",
    ])


def _get_json(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            return json.loads(response.read().decode("utf-8", errors="replace"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return None


def health_up(port):
    body = _get_json(f"http://127.0.0.1:{port}/actuator/health")
    if not body:
        return False
    return body.get("status") == "UP"


def heap_mb(port):
    used = _get_json(f"http://127.0.0.1:{port}/actuator/metrics/jvm.memory.used?tag=area:heap")
    maximum = _get_json(f"http://127.0.0.1:{port}/actuator/metrics/jvm.memory.max?tag=area:heap")

    def value(payload):
        try:
            return round(payload["measurements"][0]["value"] / (1024 * 1024))
        except (TypeError, KeyError, IndexError):
            return None

    return value(used), value(maximum)


def last_errors(root, name):
    hits = []
    for suffix in (".log", ".err.log"):
        file = Path(root) / "logs" / f"{name}{suffix}"
        if not file.exists():
            continue
        for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
            if re.search(r"ERROR|Exception|OutOfMemoryError", line):
                hits.append(line[-180:])
    return hits[-3:]


def related_notes(heal_dir, name):
    notes = []
    heal = Path(heal_dir)
    skills_path = heal / "skills.json"
    if skills_path.exists():
        try:
            skills = json.loads(skills_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            skills = []
        for skill in skills if isinstance(skills, list) else []:
            if not skill.get("verified") or not skill.get("service"):
                continue
            signal = str(skill.get("signal") or "")
            if skill.get("service") == name or name in signal or (name.startswith("payment") and "payment" in signal):
                notes.append(f"saved skill for {signal}: {json.dumps(skill.get('actions'))}")
    open_path = heal / "open.json"
    if open_path.exists():
        try:
            incident = json.loads(open_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            incident = {}
        signal = str(incident.get("signal") or "")
        if name in signal or not name:
            notes.append(f"open incident {incident.get('id')}: {signal}")
    return notes


def observe_service(root, heal_dir, name):
    try:
        processes = resolve(name)
    except KeyError:
        return f"I don't have a process named {name}."
    rss = {item["name"]: item for item in java_processes()}
    lines = []
    for process in processes:
        port = port_of(process)
        up = health_up(port)
        used, maximum = heap_mb(port)
        proc = rss.get(process)
        rss_text = f"{proc['rssMb']} MB rss, cpu {proc['cpuPercent']}%" if proc else "process not in the list"
        heap_text = "heap unavailable"
        if used is not None or maximum is not None:
            heap_text = f"heap {used if used is not None else '?'} MB of {maximum if maximum is not None else '?'} MB"
        errors = last_errors(root, process)
        error_text = " | ".join(errors) if errors else "no recent error line"
        lines.append(f"{process} port {port} {'up' if up else 'down'}; {heap_text}; {rss_text}; {error_text}")
    notes = related_notes(heal_dir, processes[0])
    if notes:
        lines.extend(notes)
    return "\n".join(lines)
