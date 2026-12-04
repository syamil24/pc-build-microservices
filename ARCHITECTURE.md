# Apex Build architecture

Apex Build is a PC-builder shop. The browser talks to one gateway. Each business area is its own Spring Boot service with its own PostgreSQL database. Services call each other over HTTP through Eureka, and they tell each other about facts that already happened over Kafka.

Java 21, Spring Boot 3.5, Spring Cloud 2025. Prices are Malaysian ringgit stored as integer cents (`priceCents`). A service never reads another service's database.

## Shape

```text
browser (Vite, :5173)
    |
    |  /api
    v
gateway (:8080) ---- strips inbound X-Internal-Token, checks the bearer token
    |
    +-- auth (:8081)            apex_auth
    +-- user (:8082)            apex_user
    +-- inventory (:8083)       apex_inventory     catalog, stock, reservations
    +-- order (:8084)           apex_order         cart and orders
    +-- payment (:8085)         apex_payment       also :8185 and :8285
    +-- shipping (:8086)        apex_shipping
    +-- report (:8088)          apex_report
    +-- discovery / Eureka (:8761)

not on the public gateway:
    cache (:8087)  -->  Redis
    Keycloak (:8180)  realm apex, public client apex-web
    MinIO (:9000)     product image files
    Kafka (:9092)     four shop topics
```

The Vite dev server proxies `/api` to the gateway. The gateway routes by path and load-balances with the Eureka name (`lb://inventory-service`). Live ops is the exception: `/api/platform/**` is forwarded to the discovery process on port 8761.

Shared types, topic names, and JWT parsing live in `apex-common`. Servlet security, the internal-token filter, outbound HTTP, Kafka publishing, and the access log live in `apex-web`. The gateway depends on `apex-common` only. A service does not depend on another service's jar.

Inside a service the packages are `config`, `domain`, `repo`, `service`, `web`, `client`, and `messaging`. Schema changes are Flyway files in that service. Hibernate validates the schema and does not create tables.

## Services

| Service | Port | Database | Owns |
|---|---|---|---|
| gateway | 8080 | none | Routing, CORS, authentication, the arrival trace |
| auth | 8081 | `apex_auth` | Local accounts, refresh tokens, the link to Keycloak |
| user | 8082 | `apex_user` | Profile and delivery addresses |
| inventory | 8083 | `apex_inventory` | Categories, products, compatibility quotes, stock reservations |
| order | 8084 | `apex_order` | Cart, checkout, order status |
| payment | 8085, 8185, 8285 | `apex_payment` | The charge, demo till or CHIP |
| shipping | 8086 | `apex_shipping` | The emulated courier |
| cache | 8087 | Redis | The only process that speaks to Redis |
| report | 8088 | `apex_report` | Sales facts and the Jasper PDF |
| discovery | 8761 | none | Eureka and the live-ops snapshot |

`run-all` starts three payment JVMs from the same jar so the gateway can balance charges. They share `apex_payment`. Every other service is one process.

## A request

1. The shop sends `Authorization: Bearer …` to the gateway.
2. The gateway removes any `X-Internal-Token` the browser sent. That header is only for service-to-service calls.
3. Public reads (catalog, the builder quote, register, login, refresh, the CHIP callback) continue without a token. Everything else needs a valid token. `/api/platform`, `/api/reports`, and `/api/catalog/admin` also require the `ADMIN` role.
4. The gateway opens one trace and forwards the call. The service that handles it continues that same trace id and writes its own span id.
5. When one service calls another it uses `http://<eureka-name>` through `RemoteClients`, which adds `X-Internal-Token` and runs the call inside a Resilience4j circuit breaker. A 4xx from the other service is returned as that service's error. A 5xx or a timeout counts toward the breaker.

The breaker names are `inventory`, `payment`, `user`, `cache`, `shipping`, and `chip`. Cache reads are written so a catalog page still works when Redis is down.

## Sign-in

The shop signs in with Keycloak, realm `apex`, public client `apex-web`, authorization code and PKCE. Realm roles are `CUSTOMER` and `ADMIN`. The access token is an RSA JWT. `JwtService` loads the realm keys from Keycloak and reads `apex_user_id`, falling back to the Keycloak subject.

`GET /api/auth/me` upserts that id into `apex_auth.users`. Registration also publishes `apex.user.registered`. The user service creates the profile from that event, and auth tries the same create over HTTP in case the user service is already up. The Kafka event is the durable path.

Auth can still issue its own HMAC access token from `POST /api/auth/login` and `POST /api/auth/register`. The gateway accepts either kind of token. Refresh tokens for that local login are stored only as a SHA-256 hash.

## Browse and build

Inventory owns the catalog: categories, products, integer prices, stock, a JSON `specs` document, and an `image_url`. The picture bytes live in MinIO. The product row only stores the URL.

`POST /api/catalog/builder/quote` prices the chosen parts and runs the compatibility rules (socket, memory generation, and the other builder checks). The browser uses that quote while the shopper is still building. Category lists are cached for 120 seconds and a single product for 60 seconds, under keys `apex:catalog:…` and `apex:product:…`. Only the cache service talks to Redis. Other services call `http://cache-service`. There is no public `/api/cache` route.

Adding a part or a whole build writes the cart in the order database. The cart stores the product id and the price shown at the time. Checkout does not trust that price.

## Checkout

Checkout is the order service coordinating the others. It does not update their tables.

```text
shopper                order                 inventory            user              payment
  |                      |                       |                  |                  |
  | POST /checkout       |                       |                  |                  |
  |--------------------->| quote(lines)          |                  |                  |
  |                      |---------------------->|                  |                  |
  |                      | prices + compatible   |                  |                  |
  |                      |<----------------------|                  |                  |
  |                      | address snapshot      |                  |                  |
  |                      |----------------------------------------->|                  |
  |                      | save order AWAITING_PAYMENT              |                  |
  |                      | reserve(orderId)      |                  |                  |
  |                      |---------------------->| hold stock       |                  |
  |                      | charge(orderId, cents)|                  |                  |
  |                      |----------------------------------------------------------->|
  |                      | checkoutUrl           |                  |                  |
  |<---------------------|                       |                  |                  |
```

If the reserve or the charge throws, the order service releases the hold and marks the order `CANCELLED`.

The shopper then opens the checkout URL. In demo mode that is `/pay/demo/{paymentId}` on the shop, and confirming it marks the payment paid. In live mode the payment service calls CHIP and waits for `POST /api/payments/chip/callback`. Either way, a paid charge publishes `apex.payment.succeeded` and a failed charge publishes `apex.payment.failed`.

Three listeners react to a successful payment:

- Order sets the order to `PAID` and tells inventory to confirm the reservation, which takes the units out of stock.
- Shipping creates a shipment and a tracking number.
- Report reads the order over HTTP (`/api/orders/internal/{id}`) and writes one sales-fact row per line into `apex_report`. That is how the admin sales screen and the Jasper PDF get their numbers without reading `apex_order`.

A failed payment sets the order to `PAYMENT_FAILED` and releases the hold.

The courier is a timer inside shipping. Every 15 seconds it moves open shipments one step: `CREATED`, `PICKED`, `PACKED`, `SHIPPED`, `IN_TRANSIT`, `OUT_FOR_DELIVERY`, `DELIVERED`. Each step publishes `apex.shipping.updated`. When the status is `DELIVERED`, the order service sets the order to `FULFILLED`.

## Kafka

One broker, KRaft, `localhost:9092`. Topics are created on first use. The key is the user id or the order id. The body is JSON with `eventId`, `type`, `occurredAt`, `traceId`, and `payload`.

| Topic | Published by | Consumed by |
|---|---|---|
| `apex.user.registered` | auth | user |
| `apex.payment.succeeded` | payment | order, shipping, report |
| `apex.payment.failed` | payment | order |
| `apex.shipping.updated` | shipping | order |

There is no dead-letter topic. A listener logs the failure and the message stays at the committed offset the listener reached. `scripts/monitor-kafka.ps1` (and the shell twin) prints topics, partitions, offsets, consumer lag, partition size, and the latest events. It calls Kafka with `java -cp libs*` because the Windows `kafka-*.bat` tools exceed the command-line length.

## Auth boundary

| Caller | Credential |
|---|---|
| Browser | Bearer access token. The gateway rejects a browser-supplied `X-Internal-Token`. |
| Service to service | `X-Internal-Token` from `INTERNAL_SERVICE_TOKEN`, plus the Eureka address. |
| Admin screens | Bearer token whose role is `ADMIN`. |

`/api/orders/internal/**`, `/api/users/internal/**`, and `/api/inventory/reservations/**` are for services, not for the shop UI.

## Logs and traces

One shop request has one trace id from the gateway through every service that request touches. Each step has its own span id. Log lines are:

```text
2026-10-18 14:11:21.100 INFO [trace=6ad43617…] [span=aad68f92…] c.a.web.trace.AccessLogFilter - …
```

The gateway writes an arrival line when the request comes in, then the usual result line. Each service writes one result line naming the user, role, action, method, path, status, and time. Startup lines have an empty trace because no request is in progress.

Today's file is `logs/<service>.log`. Previous days move to `logs/archive` and are kept for 90 days. Payment instances log as `payment-1`, `payment-2`, and `payment-3`. Redis, MinIO, Keycloak, the shop, and Kafka's own text log are tailed by the run scripts into the same folder. Zipkin export stays off unless `ZIPKIN_ENABLED=true`.

`scripts/monitor-redis.ps1` prints server, memory, and the first 100 keys with their values.

## Deploy

A push to `master` runs `ci.yml` on GitHub-hosted runners. When it passes, `deploy.yml` runs on the self-hosted `apex-vps` runner, on the VPS itself. It sets the tracked files under `scripts` to mode 744 (with `core.fileMode false`, so git does not see the change), then runs `scripts/vps/deploy.sh`. That script writes `~/.apex-heal/deploying`, packages the jars, runs `shop.sh redeploy`, waits for the gateway and inventory, runs the smoke test, and removes the marker on exit. Pull requests also get `review.yml` (architecture rules plus a Cursor review comment) and, when CI fails, `resolve.yml` (a Cursor agent that edits the branch).

## Operations on the VPS

Two systemd services run as `github-runner` and share `~/.apex-heal`. `apex-monitor` finds problems and never changes anything. `apex-chat` talks to the owner on Telegram and fixes problems.

```text
apex-monitor (python3 -m chat_agent.monitor, every 15 s)
    host · disk · infra · 12 JVMs · Eureka · Kafka lag · new log lines
    |
    |  signal kind:subject:detail, 10-minute cooldown
    v
~/.apex-heal/queue.json  -->  open.json (one incident at a time)
                                  |
                                  v
apex-chat (Telegram)
    1. headline: what broke
    2. skills.json has this exact signal?  replay restart or heap, check health
    3. otherwise LangChain create_agent with seven tools  ----->  LangSmith traces
    4. close open.json, monitor opens the next one
```

### The monitor

`monitor.sh` starts `python3 -m chat_agent.monitor`. It uses only the standard library, so it runs on the host Python without the chat venv. Every 15 seconds it checks:

- the host: memory under 10% available or CPU over 90%, four checks in a row
- disk space and inodes over 90% on `/` and the repository
- Postgres, Redis, Kafka, Keycloak, MinIO, and the webapp
- `/actuator/health` on all 12 JVMs, including payment-2 and payment-3
- that every healthy service is registered in Eureka, for 45 seconds
- Kafka consumer lag every 5 minutes: a group over 1,000 messages behind that is not shrinking
- error lines written since the last check, named by exception class

Every finding has a stable signal, such as `health:payment-2:000`, `infra:redis:down`, or `log:order-service:NullPointerException`. When Postgres is down, the health and log signals it causes are not opened separately. When five or more services fail together, one `health:shop:down` incident is opened. While the deploy marker is fresh, only the host and disk are checked.

Findings go into `queue.json`. The open incident is never overwritten. When `open.json` is gone, the monitor opens the next queued finding that still applies. It sends its own Telegram message when an incident has waited 5 minutes unclaimed, or when `chat.heartbeat` has been silent for 3 minutes. It drops an incident that was claimed but left open for 30 minutes, and writes `monitor.heartbeat` every cycle. Once a day it downloads the pinned skill files listed in `scripts/vps/skill-sources.txt` and refuses any body whose hash changed.

`APEX_MONITOR_SKIP`, `APEX_DISK_PERCENT`, `APEX_KAFKA_LAG`, and `APEX_LAG_EVERY` in `.env` tune it.

### The chat agent

`apex-chat` runs `scripts/vps/chat_agent` from its own venv. `main.py` long-polls Telegram, writes `chat.heartbeat`, and alerts when `monitor.heartbeat` goes stale. For an incident it sends a headline naming what broke. Then it looks in `skills.json` for the exact signal. A saved restart or heap change is replayed without the model and health is checked. A replay that does not bring health back is marked so it is not replayed again, and the model takes over.

The model loop is LangChain `create_agent` running on LangGraph. `CHAT_MODEL` picks the provider (`langchain-google-genai`, `langchain-openai`, or `langchain-anthropic`). `TrimHistory` middleware sends the system text plus the latest 40 repaired messages. LangGraph's `SqliteSaver` keeps each Telegram chat in `~/.apex-heal/chat-checkpoints.sqlite`.

| Tool | Does |
|---|---|
| `observe_host`, `observe_service` | Read the machine and one service: health, heap, RSS, recent errors, saved fixes |
| `operate_service` | Restart, stop, heap, logs, smoke test, rollback, or one `application.yml` key |
| `run_command` | One bash line in the repository. Read-only commands run; changes need the owner's own ask; catastrophic commands never run |
| `read_file` | One file inside the repository |
| `emergency_fix` | Java edit through `@cursor/sdk`, then `heal-push.sh` opens a `heal/*` pull request |
| `recall_fix` | Lists the fixes in `skills.json` |

A fix is saved to `skills.json` when `operate_service` brings health back while an incident is open. There is one entry per signal.

LangSmith tracing needs no code. Setting `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY`, and `LANGSMITH_PROJECT` in `.env` makes LangChain send every model call, tool call, and result to `smith.langchain.com`. A replayed fix does not call the model, so it does not appear there.

### Hermes Agent for comparison

For the build-versus-buy demo, Hermes Agent can replace `apex-chat` on the same bot token. Only one of them may poll Telegram at a time, because Telegram answers a second poller with `409 Conflict`. The monitor, `shop.sh`, and this repository stay the same. Hermes runs as `github-runner`. Its setup is kept in `scripts/vps/hermes`, laid out like `~/.hermes`, and copied to the VPS by hand. [`scripts/vps/hermes/SETUP.md`](scripts/vps/hermes/SETUP.md) covers installation through running it as a service:

| File on the VPS | Role |
|---|---|
| `~/.hermes/config.yaml` | Model, `terminal.cwd` set to this repository, `skills.auto_load: [apex-ops]`, `approvals.mode: smart` plus `deny` rules |
| `~/.hermes/skills/apex-ops/SKILL.md` | Ports, health checks, the `shop.sh` commands, and the rules the system prompt gives `apex-chat` |
| `~/.hermes/scripts/apex_incident.py` | Gate for a 1-minute cron job. It claims `open.json`, writes `chat.heartbeat`, and wakes the agent only for a new incident |

The difference is where the rules live. `apex-chat` enforces its limits and replays its fixes in code. Hermes relies on a second model to judge commands, on `deny` patterns, and on skills the model writes and chooses to follow.

## What stays local to a service

- Money is integer cents. Nothing in the pricing path uses floating point.
- Secrets (`JWT_SECRET`, `INTERNAL_SERVICE_TOKEN`, database password, CHIP keys, Keycloak admin password) come from `.env`. They are not written into source.
- Outbound HTTP goes through `ProtectedCall`.
- A new table is a Flyway `V{n}__name.sql` in the service that owns it.
