# TasQ — Background Job Processing Service

TasQ is a Django-based background job processing service. It exposes an HTTP API for submitting jobs and uses Redis Streams to deliver work to independent workers, with PostgreSQL as the source of truth.

The implementation focuses on reliable asynchronous execution: safe client retries, at-least-once message delivery, worker crash recovery, retry backoff and protection against stale workers writing results.

## What it does

- **Job API:** submit jobs, inspect individual jobs, list and filter jobs, and view status counts.
- **Idempotent submission:** an `Idempotency-Key` prevents duplicate jobs; reusing a key with a different request body returns a conflict.
- **Asynchronous execution:** Redis Streams and consumer groups distribute jobs to worker processes.
- **Retry handling:** failed jobs are retried with exponential backoff and jitter, up to the configured attempt limit.
- **Worker recovery:** pending messages can be reclaimed after a worker failure; the database relay also recovers expired leases even if the Redis entry is missing.
- **Broker reconciliation:** queued jobs whose last Redis delivery was not claimed are republished after a configurable timeout, including jobs whose stream entries were lost.
- **Lease-safe completion:** a worker can save a result only while it still owns the job lease.
- **Operational endpoints:** Django admin, OpenAPI/Swagger documentation and a health endpoint.

## Architecture

```mermaid
flowchart LR
    Client[Client] --> API[Django REST API]
    API --> DB[(PostgreSQL)]
    API --> Publisher[Job Publisher]
    Publisher --> Stream[(Redis Stream)]
    Stream --> Worker[Worker Consumer Group]
    Worker --> Handler[Job Handler]
    Worker --> DB
    Relay[Relay Process] --> DB
    Relay --> Stream
```

PostgreSQL owns job state; Redis carries job identifiers for delivery. The relay periodically reconciles the database with Redis: it republishes stale queued deliveries and recovers expired running leases, so a missing stream entry does not permanently strand a job.

## Job lifecycle

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running: worker claims job
    running --> succeeded
    running --> failed: retry available
    running --> dead: attempts exhausted
    failed --> queued: retry becomes due
```

1. The API creates the job in the database.
2. After the transaction commits, the publisher sends the job ID to a Redis Stream.
3. A worker in the consumer group reads the message, claims the job and acquires a lease.
4. The handler executes. The result is persisted only if the worker still owns the lease; the stream message is acknowledged after the database commit.
5. If processing fails, the job is scheduled for retry with backoff, or marked dead when its attempts are exhausted. The relay republishes due work.
6. If a worker exits unexpectedly, its pending message can be reclaimed after the visibility timeout. If the message itself is missing, the relay detects the expired database lease and schedules the normal retry path.
7. If a queued job remains unclaimed longer than `JOB_REPUBLISH_TIMEOUT_SECONDS` (default: 120), the relay republishes its ID. Duplicate delivery is expected and guarded by the database state transition.

## Tech stack

| Area | Technology |
|---|---|
| API and application | Python, Django, Django REST Framework |
| Message broker | Redis Streams, consumer groups |
| Persistent storage | PostgreSQL |
| API documentation | OpenAPI / Swagger UI |
| Local infrastructure | Docker Compose |

## Run locally (Windows)

TasQ always uses PostgreSQL for persistent job state and Redis Streams for delivery. There is no SQLite fallback and no environment batch file to remember.

### One-command backend startup

Prerequisites: Docker Desktop, Python, and the project dependencies installed in the virtual environment.

```bat
.venv\Scripts\activate
pip install -r requirements.txt
scripts\start.bat
```

The startup script:
1. Starts the PostgreSQL and Redis containers.
2. Waits until both services are ready.
3. Applies all Django migrations automatically.
4. Opens separate terminals for the Django API, worker, and relay.

The API is available at http://localhost:8000.

- Swagger UI: http://localhost:8000/api/docs/
- Health check: http://localhost:8000/healthz
- Admin: create an account with `python manage.py createsuperuser`, then visit http://localhost:8000/admin/

### Frontend

In a separate terminal:

```bat
cd frontend
npm install
npm run dev
```

Open the Vite URL shown in the terminal (normally http://localhost:5173/).

### Tests

With PostgreSQL running:

```bat
python manage.py test
```

Tests use Django's dedicated test database; your development database is not used for test records.

## Run the worker pipeline

Use `scripts\start.bat` for normal local startup. Do not start Django, worker, or relay before running the script: it starts the infrastructure and applies migrations once before opening the three process terminals.

To stop the stack, stop the API, worker, and relay terminals with Ctrl+C, then run:

```bat
docker compose down
```

This preserves PostgreSQL and Redis data volumes. Do not use `docker compose down -v` unless you intentionally want to delete the stored data.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/api/v1/jobs/` | Submit a job |
| GET | `/api/v1/jobs/` | List jobs; supports `status` and `job_type` filters |
| GET | `/api/v1/jobs/{id}/` | Retrieve job details |
| GET | `/api/v1/jobs/stats/` | Get counts grouped by status |

A repeated idempotency key with the same request returns the existing job; using that key with a different request body returns `409 Conflict`.

Example request:

```bash
curl -X POST http://localhost:8000/api/v1/jobs/ \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-1" \
  -d '{"job_type":"demo.echo","payload":{"message":"hello"}}'
```

## Engineering decisions

- **Database as source of truth:** Redis transports identifiers; job state and results remain in the database.
- **Idempotency key and request hash:** client retries are safe, while conflicting reuse is detected.
- **Publish after commit:** a job is not sent to the broker before its database transaction commits.
- **At-least-once delivery:** duplicate messages are expected and handled through guarded job-state transitions.
- **Exponential backoff with jitter:** spreads retries instead of creating synchronized retry bursts.
- **Lease ownership checks:** stale workers cannot overwrite the result after another worker has taken over.
- **Acknowledgement after persistence:** a message is acknowledged only after the result or failure state has been committed.
- **Publisher abstraction:** broker publishing is separated from the API's job-creation logic.

## Scope and operational considerations

TasQ is complete for its intended scope: an API-driven background processing service with independent workers, retries, idempotent submission and lease-based recovery. It is a focused implementation rather than a full managed queue platform.

The lease visibility timeout should be configured to exceed the expected duration of a job. The relay is run as a separate process; this implementation does not include relay leader election or lease heartbeats. Redis AOF persistence is enabled in Compose, with data stored in the `redisdata` volume. The database reconciliation path remains the recovery mechanism if broker entries are nevertheless lost.

## Project structure

```
config/                 Django project and settings
jobs/models.py          Job model and state transitions
jobs/backoff.py         Exponential backoff with jitter
jobs/services.py        Job creation, publishing and statistics
jobs/queue.py           Publisher interface
jobs/redis_queue.py     Redis Streams publisher
jobs/worker.py          Worker execution and recovery
jobs/handlers.py        Handler registry and demo handlers
jobs/management/        Worker and relay commands
jobs/views.py           REST API
jobs/tests/             Unit and API tests
scripts/start.bat        Windows one-command startup and migration runner
```
