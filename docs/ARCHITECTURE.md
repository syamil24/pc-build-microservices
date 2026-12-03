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
    runner --> deploysh["scripts/vps/deploy.sh<br/>checkout SHA · mvn package · shop.sh redeploy"]
    deploysh --> jars["10 fat jars → 11 JVMs<br/>payment ×3 from one jar"]
    deploysh --> waits["wait gateway + inventory health<br/>smoke-test.sh · Telegram 'Deploy is up'"]
    monitor["apex-monitor.service<br/>monitor.sh health loop"]
    chat["apex-chat.service<br/>Telegram chat agent"]
    chat -- "emergency_fix · heal-push.sh<br/>HEAL_GITHUB_TOKEN" --> heal["GitHub heal/* branch + pull request"]
    heal -- "merge to master" --> repo
```

Also built from the same source: the React webapp (`webapp`), the shared jars `apex-common` and `apex-web`, the chat agent venv (`scripts/vps/chat-agent.sh` installs it at service start), and the infra processes started by `run-all.sh` — Postgres via `deploy/docker-compose.yml`, plus Redis, Kafka, MinIO, and Keycloak as local binaries.

## Chat agent architecture

The agent is the Python package `scripts/vps/chat_agent`, run by `apex-chat.service` from its own venv. That venv installs LangChain, LangGraph, `langgraph-checkpoint-sqlite`, and the three chat-model adapters. `main.py` long-polls Telegram with the standard library (`urllib`) and, on a separate thread, owns an open incident for at most four rounds. Each round is one LangChain `create_agent` tool loop. `TrimHistory`, a LangChain middleware, keeps the system text plus the latest 40 messages so a provider never sees an unpaired tool turn. The model id is `CHAT_MODEL`, loaded through `langchain-google-genai`, `langchain-openai`, or `langchain-anthropic`. LangGraph's `SqliteSaver` writes the thread to `~/.apex-heal/chat-checkpoints.sqlite`, keyed by the Telegram chat id.

The loop stops when the original signal is clear, when a privileged command is waiting for yes or no, or when the fourth round is still failing. Round 1 replays a matching skill before the model is called. A skill is stored only after the signal is clear, and only for a shop-jar restart, stop, or heap change. Entries without `verified` and `service` are not replayed.

Six tools sit on that agent. `observe_host` and `observe_service` read the machine and one shop service immediately. `operate_service` restarts, stops, resizes, reads logs, or smoke-tests a shop jar immediately. A config write uses `ruamel.yaml` on `application.yml`, then packages and restarts, but only after yes. A rollback, a Java edit, and a stop or restart of postgres, kafka, keycloak, or redis also wait. `guard.py` classifies `run_command` as allow, approve, or refuse. Catastrophic commands stay refused even after a yes. `read_file` reads one repository file, or one pinned note under `~/.apex-heal/imported`. `emergency_fix` always waits for yes. After yes, `emergency-edit.mjs` calls `@cursor/sdk` (`Agent.prompt`, model `composer-2.5`) and `heal-push.sh` opens the pull request. The jars are packaged and restarted only when the owner asked to apply.

```mermaid
flowchart TD
    owner["Owner on Telegram"]
    subgraph monitor["apex-monitor.service · monitor.sh"]
        loop["every 15s: /proc pressure · port health · log grep"]
        loop --> incident["open.json<br/>open · running · awaiting_approval · escalated<br/>10-minute cooldown"]
    end
    subgraph harness["apex-chat.service · chat_agent venv"]
        poll["main.py<br/>urllib getUpdates long poll<br/>heal loop, 4 rounds"]
        agent["LangChain create_agent<br/>one tool loop per round<br/>TrimHistory middleware, 40 messages"]
        model["CHAT_MODEL<br/>langchain-google-genai<br/>langchain-openai · langchain-anthropic"]
        saver["langgraph SqliteSaver<br/>chat-checkpoints.sqlite<br/>thread id = chat id"]
        poll --> agent
        agent --> model
        agent --> saver
    end
    subgraph tools["Six tools"]
        obs["observe_host · observe_service<br/>stdlib, runs now"]
        ops["operate_service<br/>shop jars now<br/>ruamel.yaml config after yes"]
        shell["run_command · read_file<br/>guard.py allow, approve, or refuse"]
        fix["emergency_fix<br/>@cursor/sdk composer-2.5<br/>then heal-push.sh"]
    end
    gates["allow runs now<br/>approve writes pending-approval.json<br/>refuse stays refused"]
    agent --> obs & ops & shell & fix
    ops & shell & fix --> gates
    gates --> pending["pending-approval.json<br/>owner replies yes or no"]
    pending --> owner
    incident --> poll
    poll --> verify["re-check the original signal"]
    verify --> skills["skills.json<br/>replay a verified shop-jar fix on round 1"]
    agent --> owner
```

The same `@cursor/sdk` agent also runs in GitHub Actions for PR review and PR repair, so there are two Cursor code paths: the cloud one on pull requests and this VPS one for an approved Java edit.
