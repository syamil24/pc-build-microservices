"""A privileged action is written here and does not run until the owner says yes."""

import json
import re
from pathlib import Path


def pending_path(heal_dir):
    return Path(heal_dir) / "pending-approval.json"


def describe(proposal):
    kind = (proposal or {}).get("kind")
    if kind == "command":
        body = proposal.get("command") or ""
    elif kind == "config":
        body = (
            f"set {proposal.get('key')} to {proposal.get('value')} on {proposal.get('name')}, "
            "then package and restart"
        )
    elif kind == "rollback":
        body = "roll back one commit and redeploy"
    elif kind == "emergency":
        body = f"edit Java and open a heal pull request: {proposal.get('instruction') or ''}"
    elif kind == "infra":
        body = f"{proposal.get('op')} {proposal.get('name')}"
    else:
        body = kind or "unknown action"
    return f"May I run this?\n{body}\nReply yes or no."


def propose(heal_dir, proposal):
    path = pending_path(heal_dir)
    if path.exists():
        return "Another approval is already waiting. Wait for yes or no."
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(proposal, indent=2) + "\n", encoding="utf-8")
    return "Waiting for approval. " + describe(proposal)


def read_pending(heal_dir):
    path = pending_path(heal_dir)
    if not path.exists():
        return None
    try:
        proposal = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(proposal, dict) or not proposal.get("kind"):
        return None
    return proposal


def clear_pending(heal_dir):
    pending_path(heal_dir).unlink(missing_ok=True)


def approval_decision(text):
    cleaned = (text or "").strip().lower()
    if re.match(r"^(yes|approve)\b", cleaned):
        return "yes"
    if re.match(r"^(no|deny)\b", cleaned):
        return "no"
    return None
