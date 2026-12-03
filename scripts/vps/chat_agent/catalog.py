"""Shop process names. The running jars are the target/*.jar files started by run-all.sh."""

SERVICES = {
    "discovery-service": {
        "module": "discovery-service",
        "port": 8761,
        "args": [],
        "database": "none",
        "calls": "none",
    },
    "cache-service": {
        "module": "cache-service",
        "port": 8087,
        "args": [],
        "database": "Redis",
        "calls": "Redis",
    },
    "auth-service": {
        "module": "auth-service",
        "port": 8081,
        "args": [],
        "database": "apex_auth",
        "calls": "Kafka",
    },
    "user-service": {
        "module": "user-service",
        "port": 8082,
        "args": [],
        "database": "apex_user",
        "calls": "Kafka",
    },
    "inventory-service": {
        "module": "inventory-service",
        "port": 8083,
        "args": [],
        "database": "apex_inventory",
        "calls": "cache-service, MinIO",
    },
    "order-service": {
        "module": "order-service",
        "port": 8084,
        "args": [],
        "database": "apex_order",
        "calls": "inventory-service, Kafka",
    },
    "shipping-service": {
        "module": "shipping-service",
        "port": 8086,
        "args": [],
        "database": "apex_shipping",
        "calls": "Kafka",
    },
    "report-service": {
        "module": "report-service",
        "port": 8088,
        "args": [],
        "database": "apex_report",
        "calls": "Kafka",
    },
    "gateway-service": {
        "module": "gateway-service",
        "port": 8080,
        "args": [],
        "database": "none",
        "calls": "the shop services",
    },
    "payment-1": {
        "module": "payment-service",
        "port": 8085,
        "args": ["--server.port=8085", "--apex.instance-id=payment-1", "--eureka.instance.instance-id=payment-1"],
        "database": "apex_payment",
        "calls": "Kafka, CHIP when live",
    },
    "payment-2": {
        "module": "payment-service",
        "port": 8185,
        "args": ["--server.port=8185", "--apex.instance-id=payment-2", "--eureka.instance.instance-id=payment-2"],
        "database": "apex_payment",
        "calls": "Kafka, CHIP when live",
    },
    "payment-3": {
        "module": "payment-service",
        "port": 8285,
        "args": ["--server.port=8285", "--apex.instance-id=payment-3", "--eureka.instance.instance-id=payment-3"],
        "database": "apex_payment",
        "calls": "Kafka, CHIP when live",
    },
}

PROTECTED = ("postgres", "kafka", "keycloak", "redis")


def resolve(name):
    """Return the process names a user name expands to.

    `payment` is the three payment jars. A single instance name stays one process.
    """
    cleaned = (name or "").strip()
    if cleaned in ("payment", "payment-service"):
        return ["payment-1", "payment-2", "payment-3"]
    if cleaned in SERVICES:
        return [cleaned]
    raise KeyError(cleaned)


def module_of(process_name):
    return SERVICES[process_name]["module"]


def port_of(process_name):
    return SERVICES[process_name]["port"]


def service_for_port(port):
    try:
        number = int(port)
    except (TypeError, ValueError):
        return None
    for name, spec in SERVICES.items():
        if spec["port"] == number:
            return name
    return None


def is_shop_target(name):
    try:
        resolve(name)
    except KeyError:
        return False
    return True


def architecture_brief():
    """Short map the agent sees. Ports and databases come from SERVICES."""
    lines = ["Shop map. Each service has its own database and does not read another service's database. Money is integer cents."]
    seen_modules = set()
    for name, spec in SERVICES.items():
        module = spec["module"]
        if module in seen_modules and module == "payment-service":
            continue
        seen_modules.add(module)
        if module == "payment-service":
            lines.append(
                "payment-service ports 8085 payment-1, 8185 payment-2, 8285 payment-3; "
                f"database {spec['database']}; calls {spec['calls']}. "
                "The gateway load-balances the three JVMs."
            )
            continue
        lines.append(
            f"{name} port {spec['port']}; database {spec['database']}; calls {spec['calls']}."
        )
    lines.append(
        "order-service calls inventory-service for quote and reserve. "
        "inventory-service stores image bytes in MinIO and calls cache-service. "
        "cache-service is the only process that talks to Redis."
    )
    lines.append(
        "postgres, kafka, keycloak, redis, MinIO, and Caddy are not shop jars. "
        "Stopping or restarting them waits for approval."
    )
    return "\n".join(lines)
