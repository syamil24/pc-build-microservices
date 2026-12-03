from incidents import incident_is_new, incident_prompt, next_step, next_turn, should_start_heal, skill_key
from observe import log_exception_active


def test_a_new_incident_is_handled_once():
    incident = {"id": "20261120120000", "signal": "health 8085 000"}
    assert incident_is_new(incident, None)
    assert not incident_is_new(incident, "20261120120000")
    assert incident_is_new(incident, "20261120110000")


def test_prompt_names_the_signal_and_does_not_ask_for_a_code_edit():
    text = incident_prompt({"id": "9", "signal": "health 8085 000", "report": "health 8085 000"})
    assert "health 8085 000" in text
    assert "payment-1" in text
    assert "8080" in text
    assert "emergency" not in text.lower()
    assert "pull request" not in text.lower()


def test_only_an_open_or_running_incident_starts():
    assert should_start_heal({"id": "1"})
    assert should_start_heal({"id": "1", "status": "open"})
    assert should_start_heal({"id": "1", "status": "running"})
    assert not should_start_heal({"id": "1", "status": "awaiting_approval"})
    assert not should_start_heal({"id": "1", "status": "escalated"})


def test_owner_chat_comes_before_another_heal_round():
    assert next_turn(["is the disk full?"], True) == "chat"
    assert next_turn([], True) == "heal"
    assert next_turn([], False) == "poll"


def test_loop_pauses_clears_and_escalates():
    assert next_step(True, True, 1) == "clear"
    assert next_step(False, True, 2) == "awaiting_approval"
    assert next_step(False, False, 3) == "continue"
    assert next_step(False, False, 4) == "escalated"


def test_log_signal_keeps_the_exception_class():
    signal = (
        "payment-2.log com.netflix.discovery.shared.transport.TransportException: "
        "Cannot execute request on any known server"
    )
    assert skill_key(signal) == "payment-2.log com.netflix.discovery.shared.transport.TransportException"


def test_a_stale_log_line_is_clear(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    path = logs / "payment-2.log"
    path.write_text("TransportException: old\n", encoding="utf-8")
    old = path.stat().st_mtime - 120
    import os
    os.utime(path, (old, old))
    assert not log_exception_active(tmp_path, "payment-2.log", "TransportException")


def test_a_fresh_log_exception_is_still_active(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "payment-2.log").write_text("TransportException: now\n", encoding="utf-8")
    assert log_exception_active(tmp_path, "payment-2.log", "TransportException")


def test_a_missing_runtime_is_reported():
    from observe import runtime_version

    assert runtime_version("apex-not-installed-bin", ["--version"]) == "apex-not-installed-bin not installed"
