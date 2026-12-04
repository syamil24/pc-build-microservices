# Architecture

The full write-up is [ARCHITECTURE.md](../ARCHITECTURE.md) at the repo root. The map below is the short version.

Apex Build is a PC-builder shop. The browser talks only to the gateway. Each bounded context has its own PostgreSQL database, and services talk over HTTP or Kafka.

```mermaid
flowchart LR
  web[Webapp] --> gw[Gateway]
  gw --> auth[Auth]
  gw --> user[User]
  gw --> inv[Inventory]
  gw --> order[Order]
  gw --> pay[Payment]
  gw --> ship[Shipping]
  gw --> disc[Discovery]
  gw --> report[Report]
  order --> inv
  order --> user
  order --> pay
  inv --> cache[Cache service]
  auth --> user
  pay --> chip[CHIP or demo till]
  auth --> kafka[Kafka]
  pay --> kafka
  ship --> kafka
  kafka --> user
  kafka --> order
  kafka --> ship
  kafka --> report
  report --> order
  cache --> redis[(Redis)]
  disc --> eureka[Eureka registry]
  auth --> pg[(Postgres schemas)]
```

## Services

| Service | Port | Database | Responsibility |
| --- | --- | --- | --- |
| gateway-service | 8080 | none | Spring Cloud Gateway, Keycloak JWT check, CORS, load balance |
| discovery-service | 8761 | none | Eureka plus a poller for health, CPU, heap, and disk |
| auth-service | 8081 | apex_auth | Accounts. The shop signs in through Keycloak; this service still accepts its own password tokens |
| user-service | 8082 | apex_user | Profile and addresses |
| inventory-service | 8083 | apex_inventory | Catalog, PC compatibility, stock reservations. Image files live in MinIO; the row stores `image_url` |
| order-service | 8084 | apex_order | Cart and checkout saga |
| payment-service | 8085, 8185, 8285 | apex_payment | CHIP Collect, or the demo till |
| shipping-service | 8086 | apex_shipping | Emulated courier |
| cache-service | 8087 | Redis | The only process that talks to Redis |
| report-service | 8088 | apex_report | Jasper sales PDFs from its own sales facts |

The gateway route `lb://payment-service` spreads calls across the three payment instances. Each response carries `X-Service-Instance`.

## Checkout saga

1. The order service re-quotes the cart with inventory. Incompatible builds are rejected.
2. It creates an order, then reserves stock.
3. It asks payment for a checkout URL.
4. If that call fails, it releases the stock and cancels the order.
5. A paid CHIP callback, or the demo confirm button, publishes `apex.payment.succeeded`.
6. Order marks the order paid and confirms the reservation. Shipping opens a tracking number.
7. A scheduler moves the shipment `CREATED → PICKED → PACKED → SHIPPED → IN_TRANSIT → OUT_FOR_DELIVERY → DELIVERED`.
8. Delivery publishes `apex.shipping.updated`, and the order becomes `FULFILLED`.

`apex.payment.failed` releases stock.

## CHIP

Live mode calls `POST https://gate.chip-in.asia/api/v1/purchases/` with `Authorization: Bearer $CHIP_SECRET_KEY`. Prices are minor units (cents). The callback checks the `X-Signature` header: base64 RSA PKCS#1 v1.5 over the raw body, SHA-256, using `CHIP_PUBLIC_KEY`. CHIP rejects callback URLs that include an explicit port, so `CHIP_SUCCESS_CALLBACK` must be public `https` on 443. Redirect URLs may use `localhost`.

`CHIP_MODE=demo` (the default) never calls CHIP. The shop shows `/pay/demo/{paymentId}`.

## Resilience and tracing

Outbound HTTP uses Resilience4j. A 4xx from another Apex service does not open the breaker. Cache misses fall through to the database. Every log line includes `traceId` and `spanId` from Micrometer and Brave. RestClient and the gateway propagate the W3C trace. Zipkin export stays off unless `ZIPKIN_ENABLED=true`.

## Memory

The run scripts default to about 160MB heap, Serial GC, and tiered compilation stopped at level 1. Kafka is capped at 256MB and Redis at 64MB. That is the profile intended for an 8GB Apple Silicon laptop. Set `APEX_JVM_PROFILE=full` on a larger machine.

## User flow from the domain

The public shop is `https://shop.syamilthoughts.com`. Caddy on the VPS terminates TLS and forwards to the Vite server, which serves the React webapp and proxies `/api` to the gateway. Sign-in redirects to the public Keycloak host `https://shopauth.syamilthoughts.com/realms/apex` (authorization code with PKCE, client `apex-web`). Everything behind the gateway is loopback only.

```mermaid
flowchart TD
    shopper["Shopper browser"] -- "https://shop.syamilthoughts.com (443)" --> caddy["Caddy edge proxy (TLS)"]
    shopper -- "redirect: https://shopauth.syamilthoughts.com/realms/apex<br/>PKCE, client apex-web" --> keycloak["Keycloak :8180"]
    caddy --> vite["Vite server :5173<br/>React webapp"]
    vite -- "/api proxy" --> gw["gateway :8080<br/>JWT check · CORS · lb routes"]
    gw --> auth["auth :8081"]
    gw --> user["user :8082"]
    gw --> inv["inventory :8083"]
    gw --> order["order :8084"]
    gw --> pay["payment :8085 · :8185 · :8285 (lb)"]
    gw --> ship["shipping :8086"]
    gw --> report["report :8088"]
    gw -- "/api/platform" --> disc["discovery / Eureka :8761"]
    auth --> pg[("apex_auth")]
    user --> pg2[("apex_user")]
    inv --> pg3[("apex_inventory")]
    order --> pg4[("apex_order")]
    pay --> pg5[("apex_payment")]
    ship --> pg6[("apex_shipping")]
    report --> pg7[("apex_report")]
    inv -- "image bytes" --> minio["MinIO :9000"]
    inv -- "http://cache-service" --> cache["cache :8087"] --> redis[("Redis :6379")]
    order -- "quote · reserve over Eureka<br/>X-Internal-Token" --> inv
    auth & pay & ship --> kafka["Kafka :9092 · four topics"]
    kafka --> user & order & ship & report
    pay -- "live mode: POST purchase" --> chip["CHIP gate.chip-in.asia"]
    chip -- "signed callback on 443" --> gw
```

Postgres runs one database per bounded context; only the cache process talks to Redis; the payment jar is three JVMs behind one gateway route.

## Source and pipeline flow

The source lives on GitHub at `syamil24/pc-build-microservices`. The developer loop is `scripts/agent-pipeline.sh`; CI and review run on GitHub-hosted runners; deploys run on the self-hosted `apex-vps` runner installed on the VPS itself, so a deploy builds and restarts the shop in place.

```mermaid
flowchart TD
    dev["Developer machine<br/>scripts/agent-pipeline.sh:<br/>mvn test · webapp build + e2e · smoke<br/>push only with APEX_PUSH=true"] -- "git push" --> repo["GitHub repo<br/>syamil24/pc-build-microservices (master)"]
    repo -- "push / PR" --> ci["ci.yml · GitHub-hosted<br/>Temurin 21 · mvn -B test<br/>node 26 · webapp build + Playwright e2e"]
    repo -- "pull request" --> review["review.yml · GitHub-hosted<br/>review-rules.mjs + Cursor review agent<br/>comments on the PR"]
    ci -- "failure on a PR" --> resolve["resolve.yml · GitHub-hosted<br/>Cursor agent edits the PR branch"]
    ci -- "success on a master push" --> deploy["deploy.yml · workflow_run"]
    deploy --> runner["self-hosted runner apex-vps<br/>Linux X64 · on the VPS"]
    runner --> perms["chmod 744 on tracked scripts<br/>core.fileMode false"]
    perms --> deploysh["scripts/vps/deploy.sh<br/>writes ~/.apex-heal/deploying<br/>checkout SHA · mvn package · shop.sh redeploy"]
    deploysh --> jars["10 fat jars → 12 JVMs<br/>payment ×3 from one jar"]
    deploysh --> waits["wait gateway + inventory health<br/>smoke-test.sh · Telegram 'Deploy is up'"]
    monitor["apex-monitor.service<br/>chat_agent.monitor"]
    chat["apex-chat.service<br/>Telegram chat agent"]
    deploysh -. "marker pauses service checks" .-> monitor
    chat -- "emergency_fix · heal-push.sh<br/>HEAL_GITHUB_TOKEN" --> heal["GitHub heal/* branch + pull request"]
    heal -- "merge to master" --> repo
```

Also built from the same source: the React webapp (`webapp`), the shared jars `apex-common` and `apex-web`, the chat agent venv (`scripts/vps/chat-agent.sh` installs it at service start), and the infra processes started by `run-all.sh`: Postgres via `deploy/docker-compose.yml`, plus Redis, Kafka, MinIO, and Keycloak as local binaries.

## VPS operations agent

Two systemd services run as `github-runner` and share `~/.apex-heal`. `apex-monitor` finds problems and never changes anything. `apex-chat` talks to the owner on Telegram and fixes problems. For the build-versus-buy demo, Hermes Agent can take the place of `apex-chat` on the same bot token, one at a time.

### Monitor and incidents

`monitor.sh` starts `python3 -m chat_agent.monitor`, which uses only the standard library so it runs on the host Python. Every 15 seconds it checks the host, disk, infrastructure, every Java process, Eureka registration, Kafka consumer lag (every 5 minutes), and new log lines. Each finding has a stable signal `kind:subject:detail`, such as `health:payment-2:000` or `infra:redis:down`.

```mermaid
flowchart TD
    subgraph checks["chat_agent.monitor · every 15s"]
        host["host: memory, CPU (4 checks in a row)<br/>disk and inodes over 90%"]
        infra["infra: postgres · redis · kafka<br/>keycloak · minio · webapp"]
        health["health: all 12 JVMs<br/>5 or more failing = health:shop:down"]
        eureka["eureka: healthy but unregistered for 45s"]
        lag["kafka-lag: group over 1000 and not shrinking"]
        logs["logs: new error lines only<br/>log:service:ExceptionName"]
    end
    marker["~/.apex-heal/deploying<br/>pauses service checks"] -.-> checks
    pg_down["postgres down"] -. "hides dependent health and log signals" .-> health
    checks --> cooldown["10-minute cooldown per signal"]
    cooldown --> queue["queue.json<br/>up to 20 waiting"]
    queue -- "next one that still applies" --> open["open.json<br/>one open incident"]
    open -- "unclaimed 5 min" --> alert["Telegram alert from the monitor"]
    open -- "claimed but open 30 min" --> drop["dropped as stale"]
    beat_m["monitor.heartbeat"]
    beat_c["chat.heartbeat silent 3 min"] --> alert
```

### apex-chat (LangChain, LangGraph, LangSmith)

The agent is the Python package `scripts/vps/chat_agent`, run by `apex-chat.service` from its own venv. `main.py` long-polls Telegram, claims the open incident, and closes it when the run ends. Before calling the model it looks up `skills.json` for the exact signal. A saved restart or heap fix is replayed directly and health is checked. A replay that fails is marked so it is not replayed again, and the model takes over.

The model loop is LangChain `create_agent` on LangGraph. `TrimHistory` middleware sends the system text plus the latest 40 repaired messages. `CHAT_MODEL` picks the provider through `langchain-google-genai`, `langchain-openai`, or `langchain-anthropic`. LangGraph's `SqliteSaver` keeps each Telegram chat in `~/.apex-heal/chat-checkpoints.sqlite`.

LangSmith tracing is turned on from `.env` with `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY`, and `LANGSMITH_PROJECT`. LangChain sends every model call, tool call, and result to `smith.langchain.com` with no code change. A replayed saved fix does not call the model, so it does not appear in LangSmith.

```mermaid
flowchart TD
    owner["Owner on Telegram"]
    open["~/.apex-heal/open.json"]
    subgraph harness["apex-chat.service · chat_agent venv"]
        poll["main.py<br/>getUpdates long poll · chat.heartbeat<br/>incident headline: what broke"]
        replay["saved fix replay<br/>skills.json exact signal<br/>restart or heap only, health checked"]
        agent["LangChain create_agent<br/>TrimHistory middleware, 40 messages"]
        model["CHAT_MODEL<br/>google-genai · openai · anthropic"]
        saver["LangGraph SqliteSaver<br/>chat-checkpoints.sqlite<br/>thread id = chat id"]
    end
    subgraph tools["Seven tools"]
        obs["observe_host · observe_service"]
        ops["operate_service<br/>restart · stop · heap · logs · smoke<br/>rollback · config"]
        shell["run_command · read_file<br/>guard.py: read-only runs,<br/>changes need the owner's ask"]
        fix["emergency_fix<br/>@cursor/sdk composer-2.5 · heal-push.sh"]
        recall["recall_fix<br/>reads skills.json"]
    end
    langsmith["LangSmith<br/>traces of every model and tool call"]
    owner <--> poll
    open --> poll
    poll -- "incident" --> replay
    replay -- "no fix or it failed" --> agent
    poll -- "chat message" --> agent
    agent --> model
    agent --> saver
    agent --> obs & ops & shell & fix & recall
    ops -- "health back during an incident" --> skills["skills.json"]
    replay --> skills
    agent -. "LANGSMITH_TRACING=true" .-> langsmith
```

### Hermes Agent (plug-and-play comparison)

Hermes replaces only `apex-chat`. The monitor, `shop.sh`, and the repo stay the same. Hermes is installed as `github-runner`. Its setup is kept in `scripts/vps/hermes`, laid out like `~/.hermes`, and copied to the VPS by hand. [`scripts/vps/hermes/SETUP.md`](../scripts/vps/hermes/SETUP.md) covers installation through running it as a service:

| File on the VPS | Purpose |
| --- | --- |
| `~/.hermes/config.yaml` | Model provider, `terminal.cwd` set to this repo, `skills.auto_load: [apex-ops]`, `approvals.mode: smart` with `deny` rules |
| `~/.hermes/skills/apex-ops/SKILL.md` | The shop knowledge: ports, health checks, `shop.sh` commands, rules |
| `~/.hermes/scripts/apex_incident.py` | Pre-run gate for a 1-minute cron job. Claims `open.json`, writes `chat.heartbeat`, and wakes the agent only when an incident is open |
| `~/.hermes/skills/fix-*` | Fixes Hermes writes for itself after a fix works |

```mermaid
flowchart TD
    owner["Owner on Telegram"]
    open["~/.apex-heal/open.json"]
    subgraph hermes["Hermes gateway · github-runner · tmux or service"]
        gateway["Telegram adapter<br/>sessions per chat · MEMORY.md"]
        cron["cron every 1 min<br/>apex_incident.py gate<br/>wakeAgent only on a new incident"]
        hagent["Hermes agent loop<br/>apex-ops skill auto-loaded<br/>AGENTS.md from terminal.cwd"]
        approvals["approvals: smart<br/>deny rules always block"]
        hskills["~/.hermes/skills<br/>apex-ops · fix-* it writes itself"]
    end
    hmodel["Model from hermes model<br/>same as CHAT_MODEL for a fair test"]
    terminal["terminal tool in the repo<br/>curl actuator · shop.sh · logs"]
    owner <--> gateway
    gateway --> hagent
    open --> cron --> hagent
    hagent --> hmodel
    hagent --> approvals --> terminal
    hagent <--> hskills
```

Only one of `apex-chat` and the Hermes gateway may poll the bot token at a time. Telegram answers a second poller with `409 Conflict`. Stop one before starting the other.

| | apex-chat | Hermes |
| --- | --- | --- |
| Safety limits | Enforced in code (`guard.py`, `operate_service`) | A second model judges commands, plus `deny` rules |
| Learned fixes | `skills.json`, replayed by code and health-checked | Skills the model writes and chooses to follow |
| Tracing | LangSmith | Hermes logs and session history |
| What you write | About 1,500 lines of Python | One skill file, a few config keys, and a 20-line gate script (`scripts/vps/hermes`) |
