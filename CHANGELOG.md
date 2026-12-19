# Changelog

## Delhi NCR hackathon release · 19 December 2026

- Added Gemini 4 and ADK intake, image review, Firestore persistence and Cloud Run builds.
- Added live Shopify comparison, sandbox UCP checkout and an operator-only Razorpay Test Mode flow.
- Preserved simulated price changes across merchant discovery and corrected desktop and mobile layout issues.
- Added regression cases and browser checks for three merchants, six Inspector tabs and catalog outages.

## 1.1.0 — 18 December 2026 (engineering audit)

### Fixed
- Requests mentioning "minutes", "donuts" or "coconut" were rejected (unanchored `nuts?` pattern). Unsupported-term and time patterns now use word boundaries.
- Session reads and the live event stream took the database write lock and rewrote the row. Reads are now plain SELECTs; only stale planning runs are repaired under the lock. Under concurrent writes, read p95 dropped from 110 ms to 7 ms.
- Model replies wrapped in Markdown fences or prose were counted as provider outages. JSON is now extracted, and genuinely invalid output is reported as "invalid response".
- `/api/health` reported OK without a usable database. It now runs `SELECT 1` and returns 503 on failure.
- The release ZIP shipped a virtual environment tied to the author's PC. Setup now builds the environment on the target machine.
- The packaged launcher sent text to OpenRouter without in-app opt-in. `START-SWARM.cmd` is local-only; AI is opt-in through `START-SWARM-AI.cmd`.
- Users saw raw `TypeError` / `SyntaxError` text when the server was unreachable or returned non-JSON.
- The mobile drawer had an unlabeled close button and ignored Escape. There was no visible keyboard focus ring.
- A layout shift (CLS 0.121) when the first plan appeared, and a favicon 404.
- History loaded every session the owner had created. It is now limited to 50.

### Added
- MIT license.
- `SETUP-SWARM.cmd`, `STOP-SWARM.cmd`, `scripts/doctor.py` (prerequisite and configuration check), `scripts/stop.py` (stops only a verified SWARM server).
- Security headers: CSP, `nosniff`, `Referrer-Policy: no-referrer`. SQLite WAL mode.
- Tests: grammar acceptance and rejection (23 cases), scripted provider and ADK evaluation (17), read-during-write, security headers, OpenAPI contract, and a Playwright suite across 7 viewports.
- `scripts/live_eval.py` (opt-in live AI evaluation), `scripts/bench.py`, and `scripts/package.py` (release ZIP with a secret scan).
- GitHub Actions workflow, Ruff configuration, `.gitattributes`, Docker healthcheck.
- Documentation: API, AI agents, testing, deployment, troubleshooting, security, contributing, audit, interview preparation.

### Removed
- Unused `motion`, `tailwindcss` and `@tailwindcss/postcss` packages (30 packages). Initial JavaScript dropped from 217 to 181 KiB gzip.
- Playwright from the runtime lock (moved to `requirements-dev.txt`).

## 1.0.0 — as received

Sandbox planner with an exact split-cart optimiser, digest-bound approval, idempotent checkout and optional OpenRouter, Gemini (ADK) and NVIDIA intake.
