"""One bash line plus read-only file access. Read-only commands run immediately.
A command that changes the machine is stored for a yes. A catastrophic command
is refused even after a yes."""

import os
import subprocess
from pathlib import Path

from .actions import heal_dir, root_dir
from .approval import propose
from .guard import classify_command

COMMAND_TIMEOUT = 120
OUTPUT_LIMIT = 3000
FILE_LIMIT = 20000


def execute_command(command):
    """Run one already-classified command. Refuses the catastrophic list again."""
    line = (command or "").strip()
    if not line:
        return "No command was given."
    if classify_command(line) == "refuse":
        return "Refusing that command."
    try:
        result = subprocess.run(
            ["bash", "-c", line],
            cwd=root_dir(),
            text=True,
            capture_output=True,
            timeout=COMMAND_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return f"Timed out after {COMMAND_TIMEOUT} seconds."
    output = ((result.stdout or "") + (result.stderr or "")).strip()
    return f"exit {result.returncode}\n{output[-OUTPUT_LIMIT:]}" if output else f"exit {result.returncode}"


def run_command(command: str) -> str:
    """Run one bash command line in the repository root and return its exit code and combined output.
    Use it to inspect anything the other tools cannot see: git, ports, files, processes, disk details,
    or whether one library is installed (dpkg -s, pip show, npm ls).
    Read-only commands run now. A command that changes the machine, installs software, or rewrites
    git history waits for the owner to reply yes. Piping a download into a shell is always refused."""
    line = (command or "").strip()
    if not line:
        return "No command was given."
    if "\n" in line:
        return "Give me one command line. Chain with && or ; instead of newlines."
    decision = classify_command(line)
    if decision == "refuse":
        return "Refusing that command."
    if decision == "approve":
        return propose(heal_dir(), {"kind": "command", "command": line})
    return execute_command(line)


def _inside(root, target):
    return root == target or root in target.parents


def read_file(path: str) -> str:
    """Read one text file inside the repository, or one pinned runbook under the heal imported directory.
    Use it when a question is about a file's exact content and the answer has to quote it."""
    root = root_dir().resolve()
    imported = (heal_dir() / "imported").resolve()
    raw = (path or "").strip()
    if not raw:
        return "No path was given."
    target = Path(raw).resolve() if os.path.isabs(raw) else (root / raw).resolve()
    if not _inside(root, target) and not _inside(imported, target):
        imported_target = (imported / raw).resolve()
        if _inside(imported, imported_target):
            target = imported_target
        else:
            return "That path is outside the repository."
    if not target.is_file():
        return "That is not a file in the repository."
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return str(exc)
    if len(text) > FILE_LIMIT:
        return text[:FILE_LIMIT] + f"\n... truncated, {len(text) - FILE_LIMIT} more characters"
    return text
