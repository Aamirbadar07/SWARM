# Deployment

A public demo runs on Render's free plan (see below). It is a sandbox: fixture data, no payments, no sign-in. This page also lists what must happen before any real deployment.

## What exists

- `infrastructure/Dockerfile`: a multi-stage build. Node 26 builds the static UI; Python 3.14-slim runs FastAPI as non-root user 65532 on port 8080 with `SWARM_DEPLOYED=1` and a `/api/health` container healthcheck. `psycopg[binary]` is added for PostgreSQL.
- `docker-compose.yml`: PostgreSQL 17 plus the app, published on `127.0.0.1:8080` only. Requires `DB_PASSWORD` (URL-safe) in your shell or an untracked `.env`.
- `render.yaml`: a Render Blueprint for the public demo.
- `start.py` refuses to start in deployed mode unless `DATABASE_URL` is set explicitly (`postgresql…`, or `sqlite…` for a single-instance demo) and `APP_ORIGIN` is set (on Render it defaults to `RENDER_EXTERNAL_URL`). Deployed mode binds `0.0.0.0`, sets `Secure` cookies and disables demo controls.

## Verification status

| Item | Status |
|---|---|
| `docker compose config --quiet` | PASS |
| `docker build` / container run / plan an order | PASS in GitHub Actions (`docker` job; runs the image the way Render does). Locally BLOCKED: Docker Desktop's engine would not start |
| PostgreSQL code path (`FOR UPDATE`) | NOT TESTED |

## Public demo on Render (free plan)

1. Sign in at https://render.com with GitHub.
2. Open https://render.com/deploy?repo=https://github.com/Aamirbadar07/SWARM and choose **Deploy Blueprint**. It reads `render.yaml`: one free Docker web service, local rules only, SQLite in `/tmp`.
3. Every push to `master` redeploys it.

Free-plan behaviour: the service sleeps after about 15 idle minutes and takes up to a minute to wake. Sessions live in `/tmp`, so they reset on every restart or deploy. No AI provider is enabled, so there are no API costs. Do not add provider keys to a public instance: anyone could spend them.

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
