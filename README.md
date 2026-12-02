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
- [ ] **Part 4 - Priorities and per-client rate limiting**: priority-specific Redis streams, API-key clients, client-scoped job access, configurable per-client throttling
- [ ] Part 5 - Prometheus metrics + Grafana dashboard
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
`attempts <= max_attempts` and one job per client-scoped `Idempotency-Key`.

## Part 4: clients, priorities and rate limits

Create a client after migrations. The generated API key is displayed once; store it securely:

```bat
python manage.py create_api_client "Acme" --rate-limit 120
```

Send the key with every API request using `X-API-Key`. Jobs are scoped to their
owning client, and that client's `rate_limit_per_minute` controls API request
throttling. Configure a shared Django Redis cache before running multiple API
processes; the default local-memory cache is only suitable for single-process
development.

Priority lanes:
- `priority=10` (high) -> `taskqueue:jobs:high`
- `priority=5` (normal) -> `taskqueue:jobs`
- `priority=0` (low) -> `taskqueue:jobs:low`

Workers consume high, normal, then low streams. Priority is best-effort scheduling:
a job already running is not pre-empted.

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
curl -X POST http://localhost:8000/api/v1/jobs/ -H "X-API-Key: YOUR_API_KEY" -H "Content-Type: application/json" -H "Idempotency-Key: demo-1" -d "{\"job_type\":\"demo\",\"payload\":{\"n\":1},\"priority\":10}"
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
| Django 5.2 LTS | Long-term support, stable upgrade path |

## Known limitations (on the roadmap)

- No lease heartbeat yet: `JOB_VISIBILITY_TIMEOUT_SECONDS` must exceed your longest job.
- Priorities are stored and used for relay ordering, but there is a single stream (Part 4 adds priority lanes).

## Layout

```
config/            Django project (settings from env vars)
jobs/models.py     Job model + state machine
jobs/backoff.py    Exponential backoff with jitter (pure function)
jobs/services.py   create_job (idempotent), publish_if_due, stats
jobs/queue.py      Publisher interface
jobs/redis_queue.py  Redis Streams publisher
jobs/locking.py    Advisory lock so only one relay sweeps at a time
jobs/worker.py     Worker: claim, run, record, ack, crash recovery
jobs/handlers.py   Job handler registry + demo handlers
jobs/auth.py       API-key authentication
jobs/throttling.py Per-client rate limits
jobs/management/   run_worker, run_relay commands
scripts/env.bat    Windows helper: point a terminal at Postgres + Redis
jobs/views.py      REST API
jobs/tests/        Unit + API tests
```
