from signals import (
    COOLDOWN_SECONDS,
    QUEUE_LIMIT,
    STALE_CLAIM_SECONDS,
    UNCLAIMED_ALERT_SECONDS,
    deploy_running,
    enqueue,
    health_findings,
    lag_by_group,
    log_cause,
    open_state,
    process_of_log,
    promote,
    read_new_error_lines,
    registered_ports,
    should_alert,
    signal_key,
    streak,
    stuck_groups,
    subject_of,
)


def finding(key, service=""):
    return {"signal": key, "service": service, "detail": key}


def test_signal_names_are_stable_and_name_the_service():
    key = signal_key("health", "payment-2", "000")
    assert key == "health:payment-2:000"
    assert subject_of(key) == "payment-2"
    assert process_of_log("payment-1.err.log") == "payment-1"
    assert process_of_log("order-service.log") == "order-service"


def test_log_cause_prefers_out_of_memory_then_the_first_exception():
    assert log_cause(["ERROR boom", "java.lang.OutOfMemoryError: Java heap space"]) == "OutOfMemoryError"
    assert log_cause(["Caused by: java.lang.NullPointerException: x", "IllegalStateException"]) == "NullPointerException"
    assert log_cause(["2026-12-03 ERROR [trace=] c.a.Foo - payment declined"]) == "ERROR"


def test_only_lines_written_since_the_last_read_count(tmp_path):
    log = tmp_path / "payment-1.log"
    log.write_text("ERROR old failure\n", encoding="utf-8")
    offsets = {}
    assert read_new_error_lines(log, offsets) == []
    with log.open("a", encoding="utf-8") as handle:
        handle.write("INFO fine\nERROR java.lang.IllegalStateException: new\npartial ERR")
    assert read_new_error_lines(log, offsets) == ["ERROR java.lang.IllegalStateException: new"]
    assert read_new_error_lines(log, offsets) == []
    with log.open("a", encoding="utf-8") as handle:
        handle.write("OR finished\n")
    assert read_new_error_lines(log, offsets) == ["partial ERROR finished"]


def test_a_rotated_log_is_read_from_the_start(tmp_path):
    log = tmp_path / "order-service.log"
    log.write_text("INFO " * 100 + "\n", encoding="utf-8")
    offsets = {}
    read_new_error_lines(log, offsets)
    log.write_text("ERROR after rotation\n", encoding="utf-8")
    assert read_new_error_lines(log, offsets) == ["ERROR after rotation"]


def test_a_signal_is_queued_once_and_again_after_the_cooldown():
    queue, cooldowns = [], {}
    assert len(enqueue(queue, None, [finding("infra:redis:down")], cooldowns, 0)) == 1
    assert enqueue(queue, None, [finding("infra:redis:down")], cooldowns, 1) == []
    queue.clear()
    assert enqueue(queue, None, [finding("infra:redis:down")], cooldowns, COOLDOWN_SECONDS - 1) == []
    assert len(enqueue(queue, None, [finding("infra:redis:down")], cooldowns, COOLDOWN_SECONDS)) == 1


def test_a_new_signal_does_not_replace_the_open_incident():
    queue, cooldowns = [], {}
    open_incident = {"id": "1", "signal": "health:payment-1:000"}
    added = enqueue(queue, open_incident, [finding("health:payment-1:000"), finding("health:payment-2:000")], cooldowns, 0)
    assert [item["signal"] for item in added] == ["health:payment-2:000"]


def test_every_failure_in_one_cycle_is_queued_and_the_queue_is_capped():
    queue = []
    findings = [finding(f"health:svc-{n}:000") for n in range(QUEUE_LIMIT + 5)]
    enqueue(queue, None, findings, {}, 0)
    assert len(queue) == QUEUE_LIMIT
    assert queue[-1]["signal"] == f"health:svc-{QUEUE_LIMIT + 4}:000"


def test_promotion_skips_a_signal_that_cleared_but_keeps_a_log_event():
    queue = [finding("health:payment-2:000"), finding("log:order-service:NullPointerException"), finding("infra:redis:down")]
    incident, dropped = promote(queue, {"infra:redis:down"}, 100, "20261204000000")
    assert incident["signal"] == "log:order-service:NullPointerException"
    assert incident["id"] == "20261204000000"
    assert incident["openedAt"] == 100
    assert [item["signal"] for item in dropped] == ["health:payment-2:000"]
    incident, _ = promote(queue, {"infra:redis:down"}, 101, "x")
    assert incident["signal"] == "infra:redis:down"
    assert promote(queue, set(), 102, "y") == (None, [])


def test_open_incident_alerts_when_unclaimed_and_drops_when_stale():
    incident = {"id": "7", "openedAt": 0}
    assert open_state(incident, None, UNCLAIMED_ALERT_SECONDS - 1) == "ok"
    assert open_state(incident, None, UNCLAIMED_ALERT_SECONDS) == "unclaimed"
    assert open_state(incident, "6", UNCLAIMED_ALERT_SECONDS) == "unclaimed"
    assert open_state(incident, "7", UNCLAIMED_ALERT_SECONDS) == "ok"
    assert open_state(incident, "7", STALE_CLAIM_SECONDS) == "stale"


def test_alerts_are_rate_limited():
    alerts = {}
    assert should_alert(alerts, "chat-silent", 0)
    assert not should_alert(alerts, "chat-silent", 60)
    assert should_alert(alerts, "chat-silent", 1800)


def test_a_few_unhealthy_services_get_one_incident_each():
    found = health_findings({"payment-2": 0, "order-service": 503}, {"payment-2": 8185, "order-service": 8084})
    assert [item["signal"] for item in found] == ["health:payment-2:000", "health:order-service:503"]
    assert found[0]["service"] == "payment-2"
    assert "port 8185" in found[0]["detail"]


def test_a_shop_wide_outage_is_one_incident():
    failing = {f"svc-{n}": 0 for n in range(5)}
    found = health_findings(failing, {name: 1 for name in failing})
    assert [item["signal"] for item in found] == ["health:shop:down"]
    assert "5 services" in found[0]["detail"]


def test_a_fresh_deploy_marker_holds_checks_and_an_old_one_does_not():
    assert deploy_running("1000", 1100)
    assert not deploy_running("1000", 1000 + 1800)
    assert not deploy_running(None, 1000)
    assert not deploy_running("garbage", 1000)


def test_host_pressure_needs_a_streak():
    counts = {}
    assert not streak(counts, "host:cpu:high", True, 3)
    assert not streak(counts, "host:cpu:high", True, 3)
    assert streak(counts, "host:cpu:high", True, 3)
    assert not streak(counts, "host:cpu:high", False, 3)


def test_eureka_ports_only_count_up_instances():
    payload = {"applications": {"application": [
        {"name": "PAYMENT-SERVICE", "instance": [
            {"instanceId": "payment-1", "status": "UP", "port": {"$": 8085, "@enabled": "true"}},
            {"instanceId": "payment-2", "status": "DOWN", "port": {"$": 8185}},
        ]},
        {"name": "ORDER-SERVICE", "instance": {"status": "UP", "port": {"$": "8084"}}},
    ]}}
    assert registered_ports(payload) == {8085, 8084}
    assert registered_ports(None) == set()


def test_consumer_lag_is_summed_per_group_and_flagged_when_not_shrinking():
    text = "\n".join([
        "GROUP           TOPIC             PARTITION  CURRENT-OFFSET  LOG-END-OFFSET  LAG   CONSUMER-ID HOST CLIENT-ID",
        "order-service   payment.succeeded 0          10              900             890   -           -    -",
        "order-service   payment.succeeded 1          10              400             390   -           -    -",
        "report-service  payment.succeeded 0          5               5               0     c1          /1   r",
        "",
        "Consumer group 'auth-service' has no active members.",
    ])
    lag = lag_by_group(text)
    assert lag == {"order-service": 1280, "report-service": 0}
    assert stuck_groups(lag, {}, 1000) == []
    assert stuck_groups(lag, {"order-service": 1200}, 1000) == ["order-service"]
    assert stuck_groups(lag, {"order-service": 5000}, 1000) == []
