import json

from skills import describe_skills, find_skill, mark_result, record_skill, replayable


def test_record_replaces_the_same_signal(tmp_path):
    record_skill(tmp_path, "health 8085 000", [{"op": "restart", "service": "payment-1"}], "restart it")
    record_skill(tmp_path, "health 8085 000", [{"op": "heap", "service": "payment-1", "mb": 320}], "raise the heap")
    skills = json.loads((tmp_path / "skills.json").read_text(encoding="utf-8"))
    assert len(skills) == 1
    assert skills[0]["signal"] == "health 8085 000"
    assert skills[0]["recovered"] is True
    assert skills[0]["actions"] == [{"op": "heap", "service": "payment-1", "mb": 320}]
    assert skills[0]["reply"] == "raise the heap"


def test_record_keeps_a_different_signal(tmp_path):
    record_skill(tmp_path, "one", [{"op": "restart", "service": "order-service"}], "a")
    record_skill(tmp_path, "two", [{"op": "restart", "service": "gateway-service"}], "b")
    signals = [item["signal"] for item in json.loads((tmp_path / "skills.json").read_text(encoding="utf-8"))]
    assert signals == ["one", "two"]


def test_a_saved_fix_is_found_by_its_exact_signal(tmp_path):
    record_skill(tmp_path, "health:payment-2:000", [{"op": "restart", "service": "payment-2"}], "")
    assert find_skill(tmp_path, "health:payment-2:000")["actions"] == [{"op": "restart", "service": "payment-2"}]
    assert find_skill(tmp_path, "health:payment-2:503") is None
    assert find_skill(tmp_path, "health:payment-1:000") is None


def test_only_restart_and_heap_are_replayed_without_the_model():
    assert replayable({"actions": [{"op": "restart", "service": "payment-2"}]})
    assert replayable({"actions": [{"op": "heap", "service": "order-service", "mb": 320}]})
    assert not replayable({"actions": [{"op": "config", "service": "payment-1", "key": "a", "value": "b"}]})
    assert not replayable({"actions": [{"op": "rollback"}]})
    assert not replayable({"actions": [{"op": "restart"}]})
    assert not replayable({"actions": []})
    assert not replayable(None)


def test_a_replay_that_fails_stops_the_skill_until_a_new_fix_is_recorded(tmp_path):
    signal = "health:order-service:000"
    record_skill(tmp_path, signal, [{"op": "restart", "service": "order-service"}], "")
    mark_result(tmp_path, signal, True)
    assert find_skill(tmp_path, signal)["uses"] == 1
    mark_result(tmp_path, signal, False)
    assert find_skill(tmp_path, signal) is None
    record_skill(tmp_path, signal, [{"op": "heap", "service": "order-service", "mb": 320}], "")
    assert find_skill(tmp_path, signal)["actions"][0]["op"] == "heap"


def test_recall_lists_matching_fixes(tmp_path):
    assert describe_skills(tmp_path) == "No fix has been saved yet."
    record_skill(tmp_path, "health:payment-2:000", [{"op": "restart", "service": "payment-2"}], "")
    record_skill(tmp_path, "log:order-service:OutOfMemoryError", [{"op": "heap", "service": "order-service", "mb": 320}], "")
    text = describe_skills(tmp_path, "order-service")
    assert "set order-service heap to 320 MB" in text
    assert "payment-2" not in text
    assert describe_skills(tmp_path, "redis") == "No saved fix matches that."
