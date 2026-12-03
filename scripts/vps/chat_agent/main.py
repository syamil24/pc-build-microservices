"""Long-poll Telegram and heal an open incident until its signal clears."""

import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

from .actions import HEAL_ACTIONS, execute_pending, heal_dir, operate_service, root_dir
from .approval import approval_decision, clear_pending, describe, read_pending
from .catalog import architecture_brief
from .graph import answer, build_agent
from .incidents import MAX_ROUNDS, incident_prompt, next_step, service_for_signal, should_start_heal
from .observe import signal_is_clear
from .skills import forget_skill, matching_skill, record_skill, should_record_skill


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
    if not isinstance(incident, dict) or not incident.get("id"):
        return None
    return incident


def save_incident(incident):
    path = heal_dir() / "open.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(incident), encoding="utf-8")


def clear_incident():
    (heal_dir() / "open.json").unlink(missing_ok=True)


def _signal_clear(incident):
    return signal_is_clear(incident.get("signal"), root_dir())


def _replay(skill):
    lines = []
    for action in skill.get("actions") or []:
        op = action.get("op")
        service = action.get("service") or ""
        if op == "heap":
            lines.append(operate_service(service, "heap", mb=int(action.get("mb") or 0)))
        elif op in ("restart", "stop"):
            lines.append(operate_service(service, op))
        else:
            lines.append(f"Skipping {op}.")
    return "\n".join(line for line in lines if line)


def _one_round(agent, chat_id, incident, previous, round_index):
    actions = []
    token = HEAL_ACTIONS.set(actions)
    texts = []
    try:
        if round_index == 1:
            skill = matching_skill(heal_dir(), incident.get("signal"))
            if skill:
                texts.append(_replay(skill))
                if _signal_clear(incident):
                    return "\n".join(texts), True, list(actions)
                forget_skill(heal_dir(), incident.get("signal"))
                actions.clear()
                texts.append("The saved skill did not clear the signal.")
        prompt = incident_prompt(incident, architecture_brief(), previous)
        if texts:
            prompt = prompt + "\n" + "\n".join(texts)
        texts.append(answer(agent, chat_id, prompt))
        return "\n".join(text for text in texts if text), _signal_clear(incident), list(actions)
    finally:
        HEAL_ACTIONS.reset(token)


def _finish_clear(chat_id, incident):
    actions = incident.get("actions") or []
    if should_record_skill(True, actions):
        record_skill(
            heal_dir(),
            incident.get("signal"),
            service_for_signal(incident.get("signal")) or (actions[0].get("service") if actions else ""),
            actions,
        )
        stored = " Stored a skill for this signal."
    else:
        stored = ""
    clear_pending(heal_dir())
    clear_incident()
    send(chat_id, f"Incident {incident.get('id')} is clear.{stored}")


def _escalate(chat_id, incident):
    incident["status"] = "escalated"
    save_incident(incident)
    send(chat_id, f"Incident {incident.get('id')} is still failing after {MAX_ROUNDS} rounds.")


def resolve_incident(agent, chat_id, incident, previous=None):
    if _signal_clear(incident):
        _finish_clear(chat_id, incident)
        return
    incident["status"] = "running"
    incident.setdefault("actions", [])
    save_incident(incident)
    start = int(incident.get("round") or 0) + 1
    if start > MAX_ROUNDS:
        _escalate(chat_id, incident)
        return
    for round_index in range(start, MAX_ROUNDS + 1):
        if read_pending(heal_dir()):
            incident["status"] = "awaiting_approval"
            incident["round"] = round_index - 1
            save_incident(incident)
            send(chat_id, describe(read_pending(heal_dir())))
            return
        reply, cleared, actions = _one_round(agent, chat_id, incident, previous, round_index)
        if reply:
            send(chat_id, reply)
        incident.setdefault("actions", []).extend(actions)
        incident["round"] = round_index
        save_incident(incident)
        step = next_step(cleared, read_pending(heal_dir()) is not None, round_index)
        if step == "clear":
            _finish_clear(chat_id, incident)
            return
        if step == "awaiting_approval":
            incident["status"] = "awaiting_approval"
            save_incident(incident)
            send(chat_id, describe(read_pending(heal_dir())))
            return
        if step == "escalated":
            _escalate(chat_id, incident)
            return
        previous = f"Signal still failing: {incident.get('signal')}"
    _escalate(chat_id, incident)


def handle_text(agent, chat_id, text):
    pending = read_pending(heal_dir())
    decision = approval_decision(text)
    incident = read_incident()
    waiting = bool(incident and incident.get("status") == "awaiting_approval")
    if pending and decision is None:
        send(chat_id, "Approval is waiting. Reply yes or no.")
        return
    if pending and decision == "no":
        clear_pending(heal_dir())
        if waiting:
            send(chat_id, "Leaving that command unrun.")
            resolve_incident(agent, chat_id, incident, previous="The owner refused the pending command.")
        else:
            send(chat_id, answer(agent, chat_id, "The owner refused the pending command. Do not run it."))
        return
    if pending and decision == "yes":
        output = execute_pending(pending)
        clear_pending(heal_dir())
        send(chat_id, output)
        if waiting:
            resolve_incident(agent, chat_id, incident, previous=f"Approved command finished:\n{output}")
        else:
            send(chat_id, answer(agent, chat_id, f"The owner approved the command. Result:\n{output}"))
        return
    if waiting:
        resolve_incident(agent, chat_id, incident, previous="Continuing the incident.")
        return
    send(chat_id, "Looking.")
    send(chat_id, answer(agent, chat_id, text))
    proposal = read_pending(heal_dir())
    if proposal:
        send(chat_id, describe(proposal))


def main():
    chat_id = _chat_id()
    agent = build_agent()
    lock = threading.Lock()
    offset = read_offset()
    while True:
        incident = read_incident()
        if incident and should_start_heal(incident) and lock.acquire(blocking=False):

            def resolve():
                try:
                    current = read_incident()
                    if not current or not should_start_heal(current):
                        return
                    send(chat_id, f"Incident {current.get('id')}. Looking.")
                    resolve_incident(agent, chat_id, current)
                except Exception as exc:
                    send(chat_id, f"Incident failed. {exc}")
                finally:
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
                    handle_text(agent, chat_id, user_text)
                except Exception as exc:
                    send(chat_id, f"That run failed. {exc}")
                finally:
                    lock.release()

            threading.Thread(target=work, daemon=True).start()
