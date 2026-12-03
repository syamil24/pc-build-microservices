"""Service actions. The model picks an op. It does not get a shell."""

import contextvars
import json
import os
import subprocess
from pathlib import Path

from .approval import propose
from .catalog import PROTECTED, module_of, resolve
from .guard import asked_to_apply

USER_MESSAGE = contextvars.ContextVar("apex_user_message", default="")
HEAL_ACTIONS = contextvars.ContextVar("apex_heal_actions", default=None)


def root_dir():
    return Path(os.environ.get("APEX_ROOT") or Path(__file__).resolve().parents[3])


def heal_dir():
    return Path(os.environ.get("APEX_HEAL_DIR") or (Path.home() / ".apex-heal"))


def _run(args, timeout=120):
    result = subprocess.run(
        args,
        cwd=root_dir(),
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    output = (result.stdout or "") + (result.stderr or "")
    return result.returncode, output.strip()


def _shop(args):
    return _run(["bash", str(root_dir() / "scripts" / "vps" / "shop.sh"), *args], timeout=180)


def _apply(actions):
    heal = heal_dir()
    heal.mkdir(parents=True, exist_ok=True)
    path = heal / "chat-decision.json"
    path.write_text(json.dumps({"actions": actions}), encoding="utf-8")
    return _run(
        ["node", str(root_dir() / "scripts" / "vps" / "apply-actions.mjs"), str(path), "confirmed"],
        timeout=900,
    )


def _note(actions):
    bucket = HEAL_ACTIONS.get()
    if isinstance(bucket, list):
        bucket.extend(actions)


def _coerce(raw):
    text = str(raw).strip()
    lowered = text.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if text.lstrip("-").isdigit():
        return int(text)
    return text


def _application_file(module):
    path = (root_dir() / "services" / module / "src" / "main" / "resources" / "application.yml").resolve()
    root = root_dir().resolve()
    if root not in path.parents or path.name != "application.yml":
        raise ValueError("That path is not a service application.yml.")
    if not path.exists():
        raise ValueError(f"Missing {path}.")
    return path


def _set_yaml_key(path, dotted, raw):
    from ruamel.yaml import YAML

    parts = [part for part in str(dotted).split(".") if part and part not in (".", "..")]
    if not parts or ".".join(parts) != str(dotted).strip("."):
        raise ValueError("The key has to be a dotted path such as apex.chip.mode.")
    yaml = YAML()
    yaml.preserve_quotes = True
    with path.open(encoding="utf-8") as handle:
        data = yaml.load(handle)
    if data is None:
        data = {}
    cursor = data
    for part in parts[:-1]:
        nxt = cursor.get(part) if hasattr(cursor, "get") else None
        if not isinstance(nxt, dict):
            from ruamel.yaml.comments import CommentedMap
            nxt = CommentedMap()
            cursor[part] = nxt
        cursor = nxt
    cursor[parts[-1]] = _coerce(raw)
    with path.open("w", encoding="utf-8") as handle:
        yaml.dump(data, handle)


def _apply_config(name, key, value):
    try:
        processes = resolve(name)
    except KeyError:
        return f"I don't have a process named {name}."
    module = module_of(processes[0])
    try:
        path = _application_file(module)
        _set_yaml_key(path, key, value)
    except (ValueError, OSError) as exc:
        return str(exc)
    code, output = _run(
        ["mvn", "-B", "-pl", f"services/{module}", "-am", "-DskipTests", "package"],
        timeout=900,
    )
    if code != 0:
        return f"Edited {path} but packaging failed.\n{output[-1500:]}"
    code, restart_out = _shop(["restart", name])
    detail = f"Set {key} in {path.name} for {module}, packaged, and restarted {name}."
    if code != 0:
        return detail + f"\nRestart failed.\n{restart_out[-1500:]}"
    if name == "payment-1":
        detail += " payment-2 and payment-3 are still running the config they already loaded."
    if restart_out:
        detail += f"\n{restart_out}"
    return detail


def _execute_emergency(instruction, message):
    if not os.environ.get("CURSOR_API_KEY"):
        return "CURSOR_API_KEY is not set, so I cannot edit the Java."
    code, output = _run(
        ["node", str(root_dir() / "scripts" / "vps" / "emergency-edit.mjs"), instruction or message],
        timeout=900,
    )
    if code != 0:
        return output[-1500:] or "The code edit failed."
    incident_id = "manual"
    open_path = heal_dir() / "open.json"
    if open_path.exists():
        try:
            incident_id = json.loads(open_path.read_text(encoding="utf-8")).get("id") or incident_id
        except json.JSONDecodeError:
            pass
    push_code, push_out = _run(["bash", str(root_dir() / "scripts" / "vps" / "heal-push.sh"), str(incident_id)], timeout=180)
    detail = (output + "\n" + push_out).strip()
    if push_code != 0:
        return detail[-1500:] or "The edit landed but the pull request was not opened."
    if not asked_to_apply(message) and not asked_to_apply(instruction):
        return (detail + "\nThe running jars were left as they are.")[-1500:]
    source = f"{message} {instruction}"
    names = _services_in_message(source)
    if not names:
        return (detail + "\nNo service was named, so nothing was packaged or restarted.")[-1500:]
    modules = []
    for name in names:
        for process in resolve(name):
            module = module_of(process)
            if module not in modules:
                modules.append(module)
    code, package_out = _run(
        ["mvn", "-B", "-pl", ",".join(f"services/{module}" for module in modules), "-am", "-DskipTests", "package"],
        timeout=900,
    )
    if code != 0:
        return (detail + "\nPackaging failed.\n" + package_out)[-1500:]
    restarted = []
    for name in names:
        code, restart_out = _shop(["restart", name])
        restarted.append(restart_out or f"restarted {name}")
        if code != 0:
            return (detail + "\n" + "\n".join(restarted))[-1500:]
    return (detail + "\n" + "\n".join(restarted))[-1500:]


def _services_in_message(message):
    from .catalog import SERVICES

    specific = [name for name in SERVICES if f" {name} " in f" {message} "]
    if specific:
        return specific
    if " payment " in f" {message} " or " payment-service " in f" {message} ":
        return ["payment"]
    return []


def operate_service(name: str, op: str, key: str = "", value: str = "", mb: int = 0) -> str:
    """Restart, stop, resize, read logs, or smoke-test a named shop service now.

    op is one of restart, stop, heap, logs, smoke, rollback, config.
    heap needs mb. restart, stop, heap, logs, and smoke of a shop jar run immediately.
    config and rollback wait for the owner to reply yes.
    `payment` means payment-1, payment-2, and payment-3.
    postgres, kafka, keycloak, and redis logs can be read now. Stopping or restarting them waits for yes.
    """
    cleaned = (name or "").strip()
    operation = (op or "").strip().lower()
    if operation == "rollback":
        return propose(heal_dir(), {"kind": "rollback"})
    if cleaned in PROTECTED:
        if operation == "logs":
            code, output = _shop(["logs", cleaned])
            if code != 0:
                return output or f"logs {cleaned} failed"
            return output or f"logs {cleaned}"
        if operation in ("stop", "restart"):
            return propose(heal_dir(), {"kind": "infra", "name": cleaned, "op": operation})
        return f"I don't reconfigure {cleaned} from here. Stop or restart waits for approval."

    try:
        processes = resolve(cleaned)
    except KeyError:
        return f"I don't have a process named {cleaned}."

    if operation == "config":
        if not key or value == "":
            return "A config change needs the service, the YAML key, and the new value."
        return propose(heal_dir(), {"kind": "config", "name": cleaned, "key": str(key), "value": str(value)})

    if operation == "heap":
        if not mb:
            return "A heap change needs the service and a size in MB."
        actions = [{"op": "heap", "service": process, "mb": int(mb)} for process in processes]
    elif operation == "restart":
        actions = [{"op": "restart", "service": cleaned}]
    elif operation == "stop":
        actions = [{"op": "stop", "service": process} for process in processes]
    elif operation == "logs":
        actions = [{"op": "logs", "service": process} for process in processes]
    elif operation == "smoke":
        actions = [{"op": "smoke"}]
    else:
        return "op must be restart, stop, heap, logs, smoke, rollback, or config."

    code, output = _apply(actions)
    if code != 0:
        return output[-1500:] or f"{operation} failed"
    if operation in ("restart", "stop", "heap"):
        _note(actions)
    return output[-1500:] or f"{operation} {cleaned}"


def emergency_fix(instruction: str) -> str:
    """Ask before editing Java. The edit, the heal pull request, and any package run only after the owner replies yes."""
    message = USER_MESSAGE.get()
    if not os.environ.get("CURSOR_API_KEY"):
        return "CURSOR_API_KEY is not set, so I cannot edit the Java."
    return propose(heal_dir(), {
        "kind": "emergency",
        "instruction": instruction or message,
        "message": message,
    })


def execute_pending(proposal):
    """Run a proposal the owner already approved. Catastrophic commands are refused again."""
    kind = (proposal or {}).get("kind")
    if kind == "command":
        from .guard import classify_command
        from .shell import execute_command

        command = proposal.get("command") or ""
        if classify_command(command) == "refuse":
            return "Refusing that command."
        return execute_command(command)
    if kind == "rollback":
        code, output = _apply([{"op": "rollback"}])
        if code != 0:
            return output[-1500:] or "rollback failed"
        return output[-1500:] or "rolled back one commit and redeployed"
    if kind == "config":
        return _apply_config(proposal.get("name") or "", proposal.get("key") or "", proposal.get("value") or "")
    if kind == "emergency":
        return _execute_emergency(proposal.get("instruction") or "", proposal.get("message") or "")
    if kind == "infra":
        operation = proposal.get("op") or "stop"
        name = proposal.get("name") or ""
        if name not in PROTECTED or operation not in ("stop", "restart"):
            return "That infra action is not one I can run."
        code, output = _shop([operation, name])
        if code != 0:
            return output[-1500:] or f"{operation} {name} failed"
        return output or f"{operation} {name}"
    return "Nothing was waiting."
