"""Recovered fixes, keyed by the monitor signal that opened the incident."""

import json
import time
from pathlib import Path

REPLAYABLE_OPS = ("restart", "heap")


def _path(heal_dir):
    return Path(heal_dir) / "skills.json"


def load_skills(heal_dir):
    path = _path(heal_dir)
    if not path.exists():
        return []
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    return parsed if isinstance(parsed, list) else []


def _save(heal_dir, skills):
    path = _path(heal_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(skills, indent=2) + "\n", encoding="utf-8")


def record_skill(heal_dir, signal, actions, reply):
    current = load_skills(heal_dir)
    kept = [skill for skill in current if skill.get("signal") != signal]
    entry = {
        "signal": signal,
        "actions": actions,
        "recovered": True,
        "reply": reply or "",
        "recordedAt": int(time.time()),
        "uses": 0,
    }
    kept.append(entry)
    _save(heal_dir, kept)
    return entry


def find_skill(heal_dir, signal):
    for skill in load_skills(heal_dir):
        if skill.get("signal") == signal and skill.get("recovered"):
            return skill
    return None


def replayable(skill):
    """Only a restart or a heap change is replayed without the model."""
    actions = (skill or {}).get("actions") or []
    return bool(actions) and all(
        isinstance(action, dict) and action.get("op") in REPLAYABLE_OPS and action.get("service")
        for action in actions
    )


def mark_result(heal_dir, signal, worked):
    """Count a replay that worked. A replay that did not bring health back stops
    the skill from being replayed again until a new fix is recorded."""
    skills = load_skills(heal_dir)
    for skill in skills:
        if skill.get("signal") != signal:
            continue
        if worked:
            skill["uses"] = int(skill.get("uses") or 0) + 1
            skill["lastUsedAt"] = int(time.time())
        else:
            skill["recovered"] = False
            skill["failedAt"] = int(time.time())
    _save(heal_dir, skills)


def summarize(actions):
    parts = []
    for action in actions or []:
        op = action.get("op")
        if op == "heap":
            parts.append(f"set {action.get('service')} heap to {action.get('mb')} MB")
        elif action.get("service"):
            parts.append(f"{op} {action.get('service')}")
        else:
            parts.append(str(op))
    return ", ".join(parts) or "no actions"


def describe_skills(heal_dir, query=""):
    needle = (query or "").strip().lower()
    lines = []
    for skill in load_skills(heal_dir):
        signal = str(skill.get("signal") or "")
        if needle and needle not in signal.lower() and needle not in json.dumps(skill.get("actions")).lower():
            continue
        state = "works" if skill.get("recovered") else "failed on its last replay"
        lines.append(f"{signal}: {summarize(skill.get('actions'))} ({state}, replayed {skill.get('uses') or 0} times)")
    if not lines:
        return "No saved fix matches that." if needle else "No fix has been saved yet."
    return "\n".join(lines[-20:])
