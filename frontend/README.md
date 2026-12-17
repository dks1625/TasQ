# TasQ Frontend

A React + TypeScript operations dashboard for the existing TasQ Django REST API.

## Requirements

- Node.js 20 or newer
- TasQ backend running locally at `http://127.0.0.1:8000`
- Redis and worker/relay processes running for actual background execution

## Setup (Windows CMD)

```cmd
cd frontend
npm install
copy .env.example .env
npm run dev
```

Open http://localhost:5173.

By default, Vite proxies `/api` and `/healthz` to `http://127.0.0.1:8000`, avoiding local browser CORS issues. If the API runs at another address, update the proxy target in `vite.config.ts` and restart Vite. For a separately hosted production frontend, set `VITE_API_BASE_URL` to the API origin and configure Django CORS accordingly.

## Production build

```cmd
npm run build
npm run preview
```

## API integration

The UI uses the existing endpoints:

- `GET /healthz`
- `GET /api/v1/jobs/`
- `GET /api/v1/jobs/?status=queued`
- `GET /api/v1/jobs/?job_type=demo.echo`
- `GET /api/v1/jobs/stats/`
- `GET /api/v1/jobs/{id}/`
- `POST /api/v1/jobs/`

Job creation sends an `Idempotency-Key` header. The frontend does not add or assume backend endpoints.

## Notes

- The jobs list refreshes periodically while the page is open.
- Dashboard counts come from the existing stats endpoint.
- The health indicator checks the Django API/database health endpoint. It does not claim that Redis, workers, or the relay are healthy.
- The development proxy avoids local CORS configuration changes. No backend settings are changed by this frontend package.
- This frontend is delivered separately so it can be reviewed and copied into the TasQ repository without overwriting existing files.
