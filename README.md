# Task Queue Service

A small, reliable background-job platform: clients submit jobs over an HTTP API,
workers process them, and every job moves through an explicit, enforced lifecycle
with retries, backoff, a dead state, and idempotent submission.

100% open source, runs locally for free (SQLite by default, PostgreSQL + Redis via Docker).

## Status

- [x] **Part 1 - Django API**: job model + state machine, idempotent submission, retry/backoff logic, OpenAPI docs, admin, tests
- [x] **Part 2 - Redis Streams publisher + consumer-group workers**: acks, leases (visibility timeout), crash recovery, graceful shutdown, basic relay loop
- [x] **Part 3 - Safe multi-relay + operations**: advisory-lock mutual exclusion between relays, republish of messages Redis lost, stream cleanup, dead-job retry API
- [ ] Part 3b (optional) - Recurring / cron-style schedules
- [x] **Part 4 - API keys, per-client rate limiting, priority lanes**: hashed keys, tenant isolation, Redis token bucket, strict-priority consumption
- [x] **Part 5 - Prometheus metrics + Grafana dashboard**: API, worker and relay metrics, queue-state gauges, provisioned 16-panel dashboard
- [ ] Part 6 - Docker Compose for the full stack, GitHub Actions CI, load + chaos tests, benchmarks

## Job lifecycle

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running: worker claims job (attempts + 1)
    running --> succeeded
    running --> failed: error, attempts left
    running --> dead: error, retries exhausted
    failed --> queued: backoff elapsed (scheduler)
```

Illegal moves raise `InvalidTransition`. The database also enforces
`attempts <= max_attempts` and one job per `Idempotency-Key`.

## Quick start (Windows cmd; on macOS/Linux use `source .venv/bin/activate`)

```bat
uv venv
.venv\Scripts\activate
uv pip install -r requirements.txt

python manage.py makemigrations jobs
python manage.py migrate
python manage.py test
python manage.py runserver
```

- Swagger UI: http://localhost:8000/api/docs/
- Admin: `python manage.py createsuperuser`, then http://localhost:8000/admin/
- Health: http://localhost:8000/healthz

Optional PostgreSQL + Redis (needs Docker):

```bat
docker compose up -d
set POSTGRES_DB=taskqueue
python manage.py migrate
```

## Run the full pipeline (API + Redis + worker + relay)

Open **four** terminals in the project folder (each: `.venv\Scripts\activate`, then `call scripts\env.bat`).

```bat
docker compose up -d                  :: once: PostgreSQL + Redis
python manage.py migrate              :: once
python manage.py runserver            :: terminal 1: API
python manage.py run_worker           :: terminal 2: worker (start more to scale out)
python manage.py run_relay            :: terminal 3: retries + broker-outage recovery
```

Submit jobs from Swagger (`/api/docs/`) or curl, then watch terminal 2 and `GET /api/v1/jobs/stats/`:

| `job_type` | Behaviour |
|---|---|
| `demo.echo` | Succeeds immediately |
| `demo.sleep` | Sleeps `payload.seconds` |
| `demo.flaky` | Fails randomly (`payload.failure_rate`) so you can watch retries |
| `demo.fail` | Always fails: retries, then `dead` |
| `demo.crash` | Kills the worker process (debug only): watch the job recover after the lease expires |

## How a job flows

1. `POST /jobs/` writes the row (`queued`) and, after commit, publishes the id to a Redis Stream.
2. A worker in the consumer group reads it, locks the row, moves it to `running` and takes a lease.
3. The handler runs. The result is saved **only if the worker still holds the lease**, then the message is ACKed.
4. On error: `failed` with a backoff `run_at` (or `dead` if attempts are used up). The relay promotes it back to `queued` and republishes.
5. If a worker dies mid-job, its message stays pending. After the visibility timeout another worker reclaims it, sees the expired lease, fails that attempt and the normal retry path takes over.

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/jobs/` | Submit a job (`201` new, `200` idempotent replay, `409` key reused with different body) |
| GET | `/api/v1/jobs/` | List jobs; filter with `?status=` and `?job_type=`; paginated |
| GET | `/api/v1/jobs/{id}/` | Job details |
| GET | `/api/v1/jobs/stats/` | Counts per status |
| POST | `/api/v1/jobs/{id}/retry/` | Send a `dead` job back to the queue with fresh attempts (`409` if it is not dead) |

```bat
curl -X POST http://localhost:8000/api/v1/jobs/ -H "Content-Type: application/json" -H "Idempotency-Key: demo-1" -d "{\"job_type\":\"demo\",\"payload\":{\"n\":1},\"priority\":10}"
```

## Design decisions

| Decision | Why |
|---|---|
| State machine in code **and** DB constraints | Bugs in one layer cannot corrupt data in the other |
| Idempotency key + request hash | Client retries are safe; reusing a key with a different body is detected (409) |
| Publish via `transaction.on_commit`, with `enqueued_at` as an outbox marker | A job is never published before it is committed, and a broker outage never loses a job: the scheduler publishes anything still unpublished |
| At-least-once delivery | Duplicates are possible, but only a `queued` job can become `running`, so a duplicate delivery is ignored |
| Retry backoff with full jitter | Avoids synchronized retry storms |
| Broker behind a tiny `JobPublisher` interface | Redis can be swapped in without touching the API |
| Partial index on unpublished jobs | Scheduler scans stay cheap as the table grows |
| Redis Streams + consumer groups | Messages stay pending until ACKed, so a crashed worker cannot lose a job |
| Postgres is the source of truth, Redis only carries ids | Broker state can be lost or duplicated without corrupting job state |
| Result saved only if the worker still owns the lease | A slow "zombie" worker cannot overwrite the outcome of the worker that took over |
| ACK after the DB commit | A crash in between causes a harmless redelivery, never a lost result |
| Advisory lock around each relay sweep | Several relays can run for availability, but never sweep concurrently, so jobs are not double-published |
| Republish jobs still `queued` long after publishing | If Redis loses messages, Postgres (the source of truth) heals the queue; duplicates are harmless |
| XACK + XDEL after processing | The stream does not grow forever, and only acknowledged messages are ever deleted |
| One Redis stream per priority lane, workers read high to low | Urgent jobs overtake a backlog without a separate worker pool |
| Token bucket in a Redis Lua script | Allows bursts, enforces a sustained rate, and is atomic across API processes |
| Rate limiter fails open | A limiter outage must not become an API outage |
| Only a hash of each API key is stored | A database leak does not leak usable keys |
| Idempotency keys scoped per client (two partial unique constraints) | Clients cannot collide, and NULL-owner rows are still deduplicated |
| Queue state computed at scrape time from Postgres/Redis | Gauges are always accurate and need no instrumentation in every code path |
| Separate metrics registry per process type | API, worker and relay each expose only what they own |
| Bounded metric labels | Prevents cardinality explosions from client-supplied values |
| Workers wait (1s doubling to 30s) and reconnect when Redis is down, recreating the consumer group if needed | A broker restart is an inconvenience, not an outage that needs someone to restart workers |
| Django 5.2 LTS | Long-term support, stable upgrade path |

## API keys, rate limits and priorities

```bat
python manage.py create_client acme --rate 120 --burst 30
```

The key (`tq_...`) is printed **once**; only its hash is stored. Send it as a header:

```bat
curl -X POST http://localhost:8000/api/v1/jobs/ -H "X-API-Key: tq_yourkey" -H "Content-Type: application/json" -d "{\"job_type\":\"demo.echo\"}"
```

- **Isolation:** a client only sees its own jobs, and idempotency keys are scoped per client.
- **Rate limit:** a token bucket per client (per IP when no key). Creating and retrying jobs is limited; reads are not. Over the limit you get `429` with a `Retry-After` header.
- **Requiring keys:** set `JOB_API_KEY_REQUIRED=1` to reject anonymous requests (`401`). Off by default so Swagger works out of the box.
- **Backends:** `RATE_LIMIT_BACKEND=memory` (per process), `redis` (shared across API processes; set by `scripts\env.bat`) or `off`.
- **Priorities:** `priority` 10, 5 and 0 map to the `high`, `normal` and `low` Redis streams. Workers always drain `high` first, then `normal`, then `low`.

## Monitoring

```bat
docker compose up -d
```

This also starts **Prometheus** (http://localhost:9090) and **Grafana** (http://localhost:3000, dashboard **Task Queue**, no login needed to view; admin/admin to edit). Everything is open source and free.

| Process | Metrics URL | Contains |
|---|---|---|
| API | `http://localhost:8000/metrics` | request rate and latency, submissions, rate-limit rejections, **queue state read at scrape time** (jobs per status, longest wait, unpublished jobs, Redis stream depth) |
| Worker | `http://localhost:9101/metrics` (next free port if busy) | outcomes per job type, handler duration, queue-wait time, busy flag |
| Relay | `http://localhost:9201/metrics` | sweeps, promotions, publications |

Check http://localhost:9090/targets: the API, your workers and your relay should show **UP**. Targets for processes you did not start show DOWN, which is fine.

What the dashboard answers: Is work piling up (longest wait, queue wait p95)? Are jobs failing (success rate, dead jobs, failures by outcome)? Is a worker crashing (`lease_expired`)? Is the relay healthy (unpublished jobs)? Is the API healthy (latency, errors, rate limiting)?

Metric labels are deliberately bounded (URL patterns, handler names, fixed outcomes; unknown job types share one label), so a client cannot blow up Prometheus by inventing job types.

## Known limitations (on the roadmap)

- No lease heartbeat yet: `JOB_VISIBILITY_TIMEOUT_SECONDS` must exceed your longest job.
- Strict priority can starve the `low` lane while `high` traffic is constant (an aging or weighted scheme would fix this).
- Anonymous rate limiting uses the connecting IP; behind a proxy, configure DRF's `NUM_PROXIES`.
- `/metrics` is unauthenticated; keep it on a private network. There is no alerting yet (Alertmanager rules are a natural next step).
- The rate limiter fails open: if Redis is down, requests are allowed rather than rejected.

## Layout

```
config/            Django project (settings from env vars)
jobs/models.py     Job model + state machine
jobs/backoff.py    Exponential backoff with jitter (pure function)
jobs/services.py   create_job (idempotent), publish_if_due, stats
jobs/queue.py      Publisher interface
jobs/redis_queue.py  Redis Streams publisher
jobs/locking.py    Advisory lock so only one relay sweeps at a time
jobs/metrics.py    Prometheus metrics (separate registries for API, worker, relay)
jobs/middleware.py Request counting and timing
monitoring/        Prometheus config + provisioned Grafana dashboard
jobs/auth.py       API-key authentication + optional "key required" permission
jobs/ratelimit.py  Token-bucket limiter (memory + Redis/Lua backends)
jobs/throttling.py DRF throttle: per client, per IP when anonymous
jobs/worker.py     Worker: claim, run, record, ack, crash recovery
jobs/handlers.py   Job handler registry + demo handlers
jobs/management/   run_worker, run_relay commands
scripts/env.bat    Windows helper: point a terminal at Postgres + Redis
jobs/views.py      REST API
jobs/tests/        Unit + API tests
```
