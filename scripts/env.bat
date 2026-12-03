@echo off
REM Point this terminal at the Docker Postgres + Redis. Run with:  call scripts\env.bat
set POSTGRES_DB=taskqueue
set POSTGRES_USER=taskqueue
set POSTGRES_PASSWORD=taskqueue
set POSTGRES_HOST=localhost
set REDIS_URL=redis://localhost:6379/0
set JOB_PUBLISHER=jobs.redis_queue.RedisStreamPublisher
set RATE_LIMIT_BACKEND=redis
echo Environment set: PostgreSQL + Redis Streams publisher.
