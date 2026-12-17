# SWARM — exact-cost procurement planner with guarded AI intake

SWARM turns a plain-language event order ("refreshments for 50 people under ₹5,000, before 4 PM") into the **provably cheapest** split cart across several merchants, explains it against the best single store, and completes a sandbox checkout only after an explicit, tamper-evident approval. AI models may read the request. They can never set prices, approve or buy.

![SWARM order planner at 1440 px](docs/screenshots/plan-1440.png)

> **Sandbox only.** Merchants, prices, stock and the clock are fictional fixtures. No real orders, payments or merchant integrations exist.

## Problem

Event organisers buying from several suppliers juggle per-store prices, delivery fees, stock and delivery cut-offs. The cheapest-looking store is often not the cheapest delivered order, and chat assistants that "just buy it" hide the arithmetic and can act on a misunderstood request.

## Solution

| Step | Who does it | Why |
|---|---|---|
| Understand the request | Local grammar, or optionally an LLM (OpenRouter Free, Gemini via Google ADK, NVIDIA) | Language is fuzzy, so a model can help, but its output is schema-validated and vetoed if unsafe |
| Discover offers | Concurrent merchant adapters with a timeout | Offline stores are skipped and reported, never guessed |
| Optimise | Exact solver: all 2ⁿ−1 merchant subsets, cheapest stock first | Guaranteed minimum delivered cost, checked by brute force in tests |
| Validate | An independent validator recomputes every line, fee and total | The optimiser cannot approve its own mistakes |
| Approve | The user approves a SHA-256 digest of revision, inputs, price books and plan | Any change to budget, stock, price or clock invalidates approval |
| Check out | Atomic transaction plus idempotency key | Double clicks, retries and restarts return the same receipts; a failure rolls back every store |

## Key features

- **Exact optimiser** with tie-breaks (fewer stores, earlier arrival, stable SKU order) and a best-single-store comparison showing the real saving.
- **Live replanning**: budget, guests, deadline and menu edits by text, quick chips or a structured form. Demo controls sell out stock, disconnect stores and advance the clock.
- **Safe AI routing**: explicit opt-in per provider, 15 s ceilings, cooldowns that honour `Retry-After`, sanitized error labels, and fallback to clearly labelled local rules. The Activity panel always names the interpretation source.
- **Trustworthy checkout**: digest-bound approval, revalidation at checkout, idempotent replay, all-or-nothing rollback (tested with an injected fault).
- **Per-browser isolation**: opaque HTTP-only cookie owner, independent inventory per session, Origin and Host guards against cross-site and DNS-rebinding requests, CSP and `nosniff` headers.
- **UCP evidence**: per-merchant checkout snapshots validated against pinned official JSON Schemas ([docs/UCP.md](docs/UCP.md)). No interoperability is claimed.
- **Windows-first tooling**: one-click setup, start and stop, plus an environment doctor.

## Architecture

```mermaid
flowchart LR
  UI["Next.js static UI<br/>(React 19, strict TS)"] -- "REST + SSE" --> API["FastAPI session coordinator<br/>backend/main.py"]
  API --> Intake{"Intake"}
  Intake -- "structured form / simple edits" --> Rules["Local grammar<br/>backend/engine.parse"]
  Intake -- "free text, opt-in" --> Router["Provider router<br/>backend/routing.py"]
  Router --> OR["OpenRouter Free"]
  Router --> ADK["Gemini via Google ADK<br/>LLM agent + review agent"]
  Router --> NV["NVIDIA"]
  Router -. "failure" .-> Rules
  API --> Disc["Concurrent discovery<br/>merchants/catalog.py"]
  Disc --> Opt["Exact optimiser + validator<br/>backend/engine.py"]
  Opt --> Digest["Revision + SHA-256 digest"]
  Digest --> Approve["Explicit approval"] --> Checkout["Idempotent atomic checkout"]
  API <--> DB[("SQLite WAL / PostgreSQL<br/>one JSON aggregate per session")]
  API --> UCP["UCP snapshot export<br/>backend/protocol.py"]
```

Details, checkout sequence and the optimality argument: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Agent roles and AI evaluation: [docs/AI_AGENTS.md](docs/AI_AGENTS.md).

## Technology

| Layer | Choice |
|---|---|
| Backend | Python 3.14 (3.12+ by design, only 3.14 tested), FastAPI 0.168, Pydantic 2.14, SQLAlchemy 2.1 Core, Uvicorn |
| Frontend | Next.js 16 static export, React 19, TypeScript 7 strict, Lucide icons, hand-written CSS |
| AI | Google ADK 2.17 + google-genai, httpx for OpenRouter and NVIDIA OpenAI-compatible endpoints |
| Data | SQLite (WAL) locally, PostgreSQL-ready (`FOR UPDATE` row locks) |
| Quality | unittest, Playwright, Ruff, Prettier, tsc, pip-audit, npm audit, GitHub Actions workflow |

## Quick start on Windows

Requirements: **Python 3.14** from [python.org](https://www.python.org/downloads/) with "Add python.exe to PATH" ticked, internet for the first setup, and Chrome or Edge. Node.js is only needed if you change the UI.

1. Extract `SWARM-Professional.zip` anywhere (or clone the repository).
2. Double-click **`START-SWARM.cmd`**. The first run installs pinned packages into `.runtime` (about 2–4 minutes) and then opens http://127.0.0.1:8765.
3. Keep the window open. Stop with Ctrl+C in that window, or double-click **`STOP-SWARM.cmd`**.

| Script | What it does |
|---|---|
| `SETUP-SWARM.cmd` | Finds Python 3.12+, creates or repairs `.runtime`, installs `requirements.lock`, builds the UI if missing, runs the doctor. `--dev` also installs test tools. |
| `START-SWARM.cmd` | Runs setup if needed, checks the environment, starts local mode on port 8765 (set `PORT` to change it), opens the browser. A second click reuses the running server. |
| `STOP-SWARM.cmd` | Stops SWARM on ports 8765 and 8766, but only after confirming that port answers as SWARM. |
| `START-SWARM-AI.cmd` | Optional private window for provider keys (kept in memory only), serves on port 8766. |
| `scripts\doctor.py` | Checks Python, packages, UI build, `.env` consistency (names only), port and database access. |

### Manual setup (PowerShell)

```powershell
python -m venv .runtime
.runtime\Scripts\python.exe -m pip install -r requirements.lock
npm --prefix frontend ci
npm --prefix frontend run build
.runtime\Scripts\python.exe start.py
```

On macOS or Linux use `python3 -m venv .runtime`, `.runtime/bin/python`, and stop with Ctrl+C. The POSIX commands are defined in the CI workflow, but neither has been run on Linux or macOS yet.

## Configuration

Copy `.env.example` to `.env` only if you need to change something. Local mode needs no keys.

| Variable | Default | Meaning |
|---|---|---|
| `SWARM_MODE` | `local` | `local` (grammar + form), `auto` (enabled providers, then local fallback), `gemini` (ADK only) |
| `SWARM_ALLOW_OPENROUTER` + `OPENROUTER_API_KEY` | `no` | OpenRouter's `openrouter/free` router with a zero price ceiling and data collection denied |
| `SWARM_ALLOW_MODEL` + `GOOGLE_API_KEY` + `GEMINI_MODEL` | `no` | Gemini through Google ADK. Billing depends on your account |
| `SWARM_ALLOW_NVIDIA` + `NVIDIA_API_KEY` (+ `_2`) + `NVIDIA_MODEL` | `no` | NVIDIA endpoint. The backup key is used only after a 401 |
| `PORT` | `8765` | Local port |
| `DATABASE_URL` | `sqlite:///swarm.db` | `postgresql+psycopg://…` for deployment |
| `SWARM_DEPLOYED`, `APP_ORIGIN` | `0`, unset | Deployment hardening. Disables demo controls and requires PostgreSQL and an exact origin |

Never put keys in the repository or the order box. `.env*` is git-ignored except the example.

## Using it

- The first visit loads a sample order: **₹3,900** delivered (samosas from Garden Kitchen, lime coolers from Citrus Market, brownies from Cocoa Corner, ₹300 delivery), saving ₹800 against the best single store (Citrus Market, ₹4,700).
- Type edits such as `Reduce the budget to ₹4,000`, `40 people`, `before 15:00`, `remove desserts`, or use the chips. `change budget` opens the structured editor.
- **Demo controls** → *Sell out Garden Kitchen snacks* replans to ₹4,550 and blocks approval when over budget.
- **Approve plan**, then **Confirm sandbox checkout**, gives one receipt per store. Reloading keeps the order. Double clicks do not duplicate it.
- The local grammar deliberately rejects what it cannot honour safely: special diets, allergens, decimals, "tomorrow", ambiguous times like "before 4". Use Edit instead.

A 90-second and a 5-minute script: [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md).

## API

Interactive docs at http://127.0.0.1:8765/docs while running. The contract is committed in `shared/openapi.json`, and a test fails if it drifts. Summary and error semantics: [docs/API.md](docs/API.md).

```
POST /api/sessions                      create an isolated session (cookie owner)
POST /api/sessions/{id}/messages        text and/or structured fields + expected rev -> planning run
GET  /api/runs/{id}/events?run=…        SSE progress (Last-Event-ID resume), polling fallback
GET  /api/sessions/{id}                 constraints, plan, alternatives, events, receipts
POST /api/plans/{id}/approve            {rev, digest}
POST /api/plans/{id}/checkout           {rev, digest} + Idempotency-Key
GET  /api/plans/{id}/ucp/{merchant}     schema-validated checkout snapshot
GET  /api/health                        mode, providers, database status
```

## Testing

```powershell
.runtime\Scripts\python.exe -m pip install -r requirements-dev.txt
.runtime\Scripts\python.exe -m unittest discover -s tests -v   # 51 tests, ~2 s, offline
.runtime\Scripts\python.exe -m ruff check . ; .runtime\Scripts\python.exe -m ruff format --check .
npm --prefix frontend run check ; npm --prefix frontend run format:check
# with SWARM running in local mode:
.runtime\Scripts\python.exe tests\e2e.py                        # 12 browser checks, 7 viewports
.runtime\Scripts\python.exe scripts\live_eval.py --yes          # optional, sends fictional prompts to enabled providers
```

The suites cover 60 randomized brute-force optimality comparisons, deadline equality, partial stock, prompt-injected catalogue text, stale approvals, concurrent checkout retries, fault rollback, restart replay, owner isolation, lock-free reads during writes, security headers, the OpenAPI contract, 14 scripted provider behaviours and 3 ADK review vetoes. Full matrix and latest results: [docs/TESTING.md](docs/TESTING.md).

## Measured performance

Same Windows 11 laptop, same conditions, baseline (as received) vs this version. Method and raw numbers in [docs/PROJECT_AUDIT.md](docs/PROJECT_AUDIT.md#6-performance).

| Metric | Before | After |
|---|---:|---:|
| Session read p95 while another client replans | 110.1 ms | 7.4 ms |
| Worst session read during writes | 253.4 ms | 27.8 ms |
| Request to priced cart, p50 | 18.3 ms | 12.3 ms |
| Initial-load JavaScript (gzip) | 217.1 KiB | 180.6 KiB |
| Cumulative Layout Shift (worst of 5 loads) | 0.121 | 0.019 |
| Largest Contentful Paint, median (local) | 204 ms | 192 ms |

## Deployment

The container recipe builds the static UI and serves it from FastAPI on port 8080 with a healthcheck. `docker-compose.yml` pairs it with PostgreSQL on localhost only. The compose file validates, but the image was **not built** in this audit because Docker Desktop could not start on the test machine. Cloud Run preparation and hosting options: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md). Nothing has been deployed.

## Project structure

```
backend/      main.py (API, sessions, approval, checkout) · engine.py (grammar, optimiser, validator)
              routing.py (provider failover) · live.py (Gemini ADK agents) · protocol.py (UCP export)
merchants/    catalog.py — fixture price books, adapters, standalone UCP discovery app
frontend/app/ page.tsx (single-page UI) · style.css · layout.tsx · icon.svg
shared/       openapi.json (contract) · ucp/ (pinned official schemas)
tests/        test_suite.py · test_parser.py · test_ai_eval.py · test_routing.py · e2e.py
scripts/      doctor.py · stop.py · package.py · bench.py · live_eval.py
docs/         architecture, API, AI agents, testing, deployment, troubleshooting, audit, demo, interview prep
infrastructure/Dockerfile · docker-compose.yml · .github/workflows/ci.yml
*.cmd         Windows setup / start / stop launchers
```

## Known limitations

- Fixture data only: three merchants, three interchangeable single-serving categories, a fixed demo clock (18 Dec 2026, 12:00 IST).
- The local grammar is intentionally narrow. Free-model interpretation was measured live at 4/7 and 5/7 on a seven-case evaluation, with timeouts and refusals ([docs/AI_AGENTS.md](docs/AI_AGENTS.md)). Gemini and NVIDIA have never been called live.
- The ADK `SequentialAgent` is deprecated upstream. Its replacement (`Workflow`) cannot yet host an LLM sub-agent, so it stays pinned.
- One JSON aggregate per session and in-process background tasks: fine for a demo, not for multi-instance scale. Restarted in-flight runs are recovered as "needs clarification" after 60 s.
- Subset enumeration is exponential in store count (7 subsets for 3 stores). Pack sizes, minimum orders or discounts would need an integer program.
- No authentication beyond the per-browser cookie. Docker, PostgreSQL and the CI workflow have not been executed here.

## Roadmap

1. Run the live AI evaluation against Gemini with an authorised key. Pick the intake model by measured accuracy, not availability.
2. Durable job queue and migrations (Alembic) before any multi-instance deployment. Verify PostgreSQL and the container.
3. Authenticated owners and retention policy. Real reservation TTLs against an independently operated UCP sandbox.
4. Integer-programming solver once pack sizes or minimum orders are introduced.

## Author

**Md Aamir Badar** — B.Tech Electrical Engineering, Institute of Engineering and Rural Technology (IERT). Interests: AI, multi-agent systems, cloud and automation.

## License

No license file is included yet, so all rights are reserved by the author by default. Choose a license (for example MIT or Apache-2.0) before accepting outside contributions.
