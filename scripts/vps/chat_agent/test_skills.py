import json

from skills import matching_skill, record_skill, should_record_skill


def test_record_replaces_the_same_signal(tmp_path):
    record_skill(tmp_path, "health 8085 000", "payment-1", [{"op": "restart", "service": "payment-1"}])
    record_skill(tmp_path, "health 8085 000", "payment-1", [{"op": "heap", "service": "payment-1", "mb": 320}])
    skills = json.loads((tmp_path / "skills.json").read_text(encoding="utf-8"))
    assert len(skills) == 1
    assert skills[0]["signal"] == "health 8085 000"
    assert skills[0]["verified"] is True
    assert skills[0]["service"] == "payment-1"
    assert skills[0]["actions"] == [{"op": "heap", "service": "payment-1", "mb": 320}]
    assert "reply" not in skills[0]


def test_record_keeps_a_different_signal(tmp_path):
    record_skill(tmp_path, "health 8084 000", "order-service", [{"op": "restart", "service": "order-service"}])
    record_skill(tmp_path, "health 8080 000", "gateway-service", [{"op": "restart", "service": "gateway-service"}])
    signals = [item["signal"] for item in json.loads((tmp_path / "skills.json").read_text(encoding="utf-8"))]
    assert signals == ["health 8084 000", "health 8080 000"]


def test_a_down_signal_is_not_stored_as_a_skill():
    actions = [{"op": "restart", "service": "payment"}]
    assert not should_record_skill(False, actions)
    assert should_record_skill(True, actions)


def test_legacy_skills_are_not_replayed(tmp_path):
    (tmp_path / "skills.json").write_text(json.dumps([
        {
            "signal": "health 8080 000",
            "actions": [{"op": "restart", "service": "payment"}],
            "recovered": True,
            "reply": "The health monitor opened an incident.",
        }
    ]), encoding="utf-8")
    assert matching_skill(tmp_path, "health 8080 000") is None


def test_a_payment_skill_does_not_match_the_gateway(tmp_path):
    record_skill(tmp_path, "health 8085 000", "payment-1", [{"op": "restart", "service": "payment-1"}])
    assert matching_skill(tmp_path, "health 8080 000") is None
    assert matching_skill(tmp_path, "health 8085 000")["service"] == "payment-1"


def test_shell_and_config_actions_are_not_a_skill():
    assert not should_record_skill(True, [{"op": "config", "service": "payment-1", "key": "a", "value": "b"}])
    assert not should_record_skill(True, [{"op": "restart", "service": "postgres"}])
