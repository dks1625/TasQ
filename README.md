# Task Queue Service

A small, reliable background-job platform: clients submit jobs over an HTTP API,
workers process them, and every job moves through an explicit, enforced lifecycle
with retries, backoff, a dead state, and idempotent submission.

100% open source, runs locally for free (SQLite by default, PostgreSQL + Redis via Docker).

## Status

- [x] **Part 1 - Django API**: job model + state machine, idempotent submission, retry/backoff logic, OpenAPI docs, admin, tests
- [ ] Part 2 - Redis Streams publisher + consumer-group workers (acks, visibility timeout)
- [ ] Part 3 - Scheduler (outbox relay, delayed jobs, retry promotion, stuck-job reclaim)
- [ ] Part 4 - Priorities and per-client rate limiting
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

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/jobs/` | Submit a job (`201` new, `200` idempotent replay, `409` key reused with different body) |
| GET | `/api/v1/jobs/` | List jobs; filter with `?status=` and `?job_type=`; paginated |
| GET | `/api/v1/jobs/{id}/` | Job details |
| GET | `/api/v1/jobs/stats/` | Counts per status |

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
| Django 5.2 LTS | Long-term support, stable upgrade path |

## Layout

```
config/            Django project (settings from env vars)
jobs/models.py     Job model + state machine
jobs/backoff.py    Exponential backoff with jitter (pure function)
jobs/services.py   create_job (idempotent), publish_if_due, stats
jobs/queue.py      Publisher interface (Redis implementation comes next)
jobs/views.py      REST API
jobs/tests/        Unit + API tests
```
