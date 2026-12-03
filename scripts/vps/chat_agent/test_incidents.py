from incidents import incident_headline, incident_is_new, incident_prompt


def test_a_new_incident_is_handled_once():
    incident = {"id": "20261120120000", "signal": "health 8085 000"}
    assert incident_is_new(incident, None)
    assert not incident_is_new(incident, "20261120120000")
    assert incident_is_new(incident, "20261120110000")


def test_prompt_names_the_signal_and_does_not_ask_for_a_code_edit():
    text = incident_prompt({"id": "9", "signal": "health 8085 000", "report": "health 8085 000"})
    assert "health 8085 000" in text
    assert "emergency" not in text.lower()
    assert "pull request" not in text.lower()


def test_headline_says_what_broke():
    incident = {"id": "20261204001118", "signal": "health:payment-2:000", "detail": "payment-2 health on port 8185 returned 000"}
    assert incident_headline(incident) == (
        "Incident 20261204001118: payment-2 health on port 8185 returned 000 (health:payment-2:000)."
    )
    assert incident_headline(incident, 2).endswith("2 more waiting after this one.")
    assert incident_headline({"id": "7", "signal": "health 8085 000"}) == "Incident 7: health 8085 000."


def test_prompt_carries_the_detail_and_a_failed_replay():
    incident = {"id": "9", "signal": "health:payment-2:000", "detail": "payment-2 health on port 8185 returned 000"}
    text = incident_prompt(incident)
    assert "health:payment-2:000" in text
    assert "port 8185 returned 000" in text
    assert "recall_fix" in text
    assert "replayed" not in text
    assert "replayed" in incident_prompt(incident, saved_fix_failed=True)
