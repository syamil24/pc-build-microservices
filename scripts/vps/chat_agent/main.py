"""Long-poll Telegram and send each message to the LangGraph agent."""

import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

from .actions import heal_dir, replay_skill
from .graph import answer, build_agent
from .incidents import incident_headline, incident_is_new, incident_prompt
from .skills import find_skill, mark_result, replayable, summarize

MONITOR_STALE_SECONDS = 180
ALERT_EVERY_SECONDS = 1800


def _token():
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or ""
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    return token


def _chat_id():
    chat_id = os.environ.get("TELEGRAM_CHAT_ID") or ""
    if not chat_id:
        raise RuntimeError("TELEGRAM_CHAT_ID is not set")
    return str(chat_id)


def _api(method, payload):
    data = urllib.parse.urlencode(payload).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{_token()}/{method}",
        data=data,
    )
    with urllib.request.urlopen(request, timeout=40) as response:
        return json.loads(response.read().decode("utf-8"))


def send(chat_id, text):
    body = text or "I don't have a reply."
    for start in range(0, len(body), 4000):
        _api("sendMessage", {"chat_id": chat_id, "text": body[start:start + 4000]})


def offset_path():
    return heal_dir() / "telegram.offset"


def read_offset():
    path = offset_path()
    if not path.exists():
        return 0
    try:
        return int(path.read_text(encoding="utf-8").strip() or "0")
    except ValueError:
        return 0


def write_offset(value):
    path = offset_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(value), encoding="utf-8")


def read_incident():
    path = heal_dir() / "open.json"
    if not path.exists():
        return None
    try:
        incident = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not incident.get("id"):
        return None
    return incident


def queued_count():
    try:
        queue = json.loads((heal_dir() / "queue.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    return len(queue) if isinstance(queue, list) else 0


def incident_is_pending(incident):
    claimed = heal_dir() / "incident.claimed"
    claimed_text = claimed.read_text(encoding="utf-8") if claimed.exists() else None
    return incident_is_new(incident, claimed_text)


def claim_incident(incident):
    path = heal_dir() / "incident.claimed"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(incident.get("id")), encoding="utf-8")


def close_incident(incident_id):
    """The monitor opens the next queued incident once open.json is gone."""
    current = read_incident()
    if current and str(current.get("id")) == str(incident_id):
        (heal_dir() / "open.json").unlink(missing_ok=True)


def try_saved_fix(chat_id, incident):
    """True when a saved fix brought health back, False when it was replayed and
    did not, None when there is no replayable fix for this signal."""
    signal = incident.get("signal")
    skill = find_skill(heal_dir(), signal)
    if not skill or not replayable(skill):
        return None
    send(chat_id, f"{incident_headline(incident, queued_count())} I fixed this before by doing {summarize(skill['actions'])}. Doing that again.")
    worked, detail = replay_skill(skill)
    mark_result(heal_dir(), signal, worked)
    if worked:
        send(chat_id, f"Incident {incident.get('id')} is fixed. Health is back.\n{detail}".strip())
        return True
    send(chat_id, f"The saved fix did not bring health back, so I am looking properly.\n{detail[-500:]}".strip())
    return False


def beat():
    path = heal_dir() / "chat.heartbeat"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(int(time.time())), encoding="utf-8")


def monitor_silent_for(started):
    """Seconds since apex-monitor last checked in, or None while it looks alive."""
    path = heal_dir() / "monitor.heartbeat"
    try:
        last = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        last = int(started)
    silent = time.time() - last
    return silent if silent > MONITOR_STALE_SECONDS else None


def main():
    chat_id = _chat_id()
    agent = build_agent()
    lock = threading.Lock()
    offset = read_offset()
    started = time.time()
    monitor_alerted = 0.0
    while True:
        beat()
        silent = monitor_silent_for(started)
        if silent and time.time() - monitor_alerted >= ALERT_EVERY_SECONDS:
            monitor_alerted = time.time()
            try:
                send(chat_id, f"apex-monitor has not checked in for {round(silent / 60)} minutes, so nothing is watching the shop.")
            except Exception as exc:
                sys.stderr.write(f"monitor alert failed: {exc}\n")
        incident = read_incident()
        if incident and incident_is_pending(incident) and lock.acquire(blocking=False):
            claim_incident(incident)

            def resolve(opened=incident):
                try:
                    fixed = try_saved_fix(chat_id, opened)
                    if fixed is None:
                        send(chat_id, f"{incident_headline(opened, queued_count())} Looking.")
                    if not fixed:
                        send(chat_id, answer(agent, chat_id, incident_prompt(opened, saved_fix_failed=fixed is False)))
                except Exception as exc:
                    send(chat_id, f"{incident_headline(opened)} The run failed. {exc}")
                finally:
                    close_incident(opened.get("id"))
                    lock.release()

            threading.Thread(target=resolve, daemon=True).start()
        try:
            body = _api("getUpdates", {"timeout": 25, "offset": offset})
        except Exception as exc:
            sys.stderr.write(f"telegram poll failed: {exc}\n")
            time.sleep(5)
            continue
        for update in body.get("result") or []:
            offset = update["update_id"] + 1
            write_offset(offset)
            message = update.get("message") or {}
            if str(message.get("chat", {}).get("id")) != chat_id:
                continue
            text = message.get("text") or ""
            if not text:
                continue
            if not lock.acquire(blocking=False):
                send(chat_id, "Still on the last one.")
                continue

            def work(user_text=text):
                try:
                    send(chat_id, "Looking.")
                    send(chat_id, answer(agent, chat_id, user_text))
                except Exception as exc:
                    send(chat_id, f"That run failed. {exc}")
                finally:
                    lock.release()

            threading.Thread(target=work, daemon=True).start()
