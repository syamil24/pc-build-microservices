"""Verified shop-jar fixes. Legacy entries without verified and service are ignored."""

import json
from pathlib import Path

try:
    from .catalog import is_shop_target
    from .incidents import service_for_signal, skill_key
except ImportError:
    from catalog import is_shop_target
    from incidents import service_for_signal, skill_key

SHOP_OPS = ("restart", "stop", "heap")


def _load(heal_dir):
    path = Path(heal_dir) / "skills.json"
    if not path.exists():
        return []
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return parsed if isinstance(parsed, list) else []


def _write(heal_dir, skills):
    heal = Path(heal_dir)
    heal.mkdir(parents=True, exist_ok=True)
    (heal / "skills.json").write_text(json.dumps(skills, indent=2) + "\n", encoding="utf-8")


def should_record_skill(cleared, actions):
    """A skill is stored only when the original signal is clear and every action
    is a shop-jar restart, stop, or heap change."""
    if not cleared or not actions:
        return False
    for action in actions:
        if not isinstance(action, dict):
            return False
        if action.get("op") not in SHOP_OPS:
            return False
        if action.get("op") == "heap" and not action.get("mb"):
            return False
        if not is_shop_target(action.get("service") or ""):
            return False
    return True


def record_skill(heal_dir, signal, service, actions):
    if not should_record_skill(True, actions):
        return None
    key = skill_key(signal)
    kept = [skill for skill in _load(heal_dir) if skill_key(skill.get("signal")) != key]
    entry = {
        "signal": key,
        "service": service or service_for_signal(signal) or "",
        "actions": actions,
        "verified": True,
    }
    kept.append(entry)
    _write(heal_dir, kept)
    return entry


def matching_skill(heal_dir, signal):
    key = skill_key(signal)
    for skill in _load(heal_dir):
        if not skill.get("verified") or not skill.get("service"):
            continue
        if skill_key(skill.get("signal")) != key:
            continue
        if not should_record_skill(True, skill.get("actions") or []):
            continue
        return skill
    return None


def forget_skill(heal_dir, signal):
    key = skill_key(signal)
    kept = [skill for skill in _load(heal_dir) if skill_key(skill.get("signal")) != key]
    _write(heal_dir, kept)
    return kept
