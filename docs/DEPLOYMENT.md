# Deployment

**Nothing has been deployed, and deploying is not authorised by this repository.** This page explains what is ready, what was verified, and what must happen before a private trial.

## What exists

- `infrastructure/Dockerfile`: a multi-stage build. Node 26 builds the static UI; Python 3.14-slim runs FastAPI as non-root user 65532 on port 8080 with `SWARM_DEPLOYED=1` and a `/api/health` container healthcheck. `psycopg[binary]` is added for PostgreSQL.
- `docker-compose.yml`: PostgreSQL 17 plus the app, published on `127.0.0.1:8080` only. Requires `DB_PASSWORD` (URL-safe) in your shell or an untracked `.env`.
- `start.py` refuses to start in deployed mode without a `postgresql…` `DATABASE_URL` and an exact `APP_ORIGIN`. Deployed mode binds `0.0.0.0`, sets `Secure` cookies and disables demo controls.

## Verification status

| Item | Status |
|---|---|
| `docker compose config --quiet` | PASS |
| `docker build` / container run / healthcheck | BLOCKED: Docker Desktop's engine would not start on the audit machine |
| PostgreSQL code path (`FOR UPDATE`) | NOT TESTED |

## Local container trial

```powershell
$env:DB_PASSWORD = "choose-a-local-password"
docker compose up --build
# open http://localhost:8080 ; stop with Ctrl+C, then: docker compose down
```

## Before any hosted trial (for example Google Cloud Run)

1. Managed PostgreSQL (Cloud SQL) with `DATABASE_URL=postgresql+psycopg://…` from Secret Manager, never from an image or repository.
2. `APP_ORIGIN` set to the exact HTTPS origin.
3. Real authentication in front of the service (for example Identity-Aware Proxy), because the cookie owner model only separates anonymous browsers.
4. Replace in-process planning tasks with a durable queue (Cloud Tasks or a worker), since Cloud Run can stop CPU between requests and multiple instances do not share tasks.
5. Add migrations (Alembic), a retention policy for sessions, request logging without bodies, budgets and alerts, and a rollback plan.
6. Keep provider keys in Secret Manager. Enable only providers whose billing you have confirmed.

## Hosting options (by fit, not verified)

| Option | Fit | Notes |
|---|---|---|
| Local Windows demo (`START-SWARM.cmd`) | Best for interviews and judging | Offline, no cost, verified |
| Cloud Run + Cloud SQL | Matches the original Google-focused brief | Needs the durable-queue change; Cloud SQL has a standing monthly cost |
| A single small VM with Docker Compose | Simplest hosted option | You manage TLS, patching and backups |
| Render, Railway or Fly.io + managed Postgres | Quick private previews | Free tiers change often; confirm limits first |
