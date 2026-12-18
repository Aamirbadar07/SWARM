# Testing

## How to run

```powershell
SETUP-SWARM.cmd --dev                                             # or: pip install -r requirements-dev.txt
.runtime\Scripts\python.exe -m unittest discover -s tests -v      # 51 tests, offline, ~2 s
.runtime\Scripts\python.exe -m ruff check . ; .runtime\Scripts\python.exe -m ruff format --check .
npm --prefix frontend run check ; npm --prefix frontend run format:check ; npm --prefix frontend run build
# start SWARM in local mode (START-SWARM.cmd), then:
.runtime\Scripts\python.exe tests\e2e.py                         # Playwright + installed Chrome
.runtime\Scripts\python.exe scripts\bench.py                     # latency numbers
.runtime\Scripts\python.exe scripts\live_eval.py --yes           # optional, external calls
```

Unit tests use a temporary SQLite database and force `SWARM_MODE=local`, so they never touch `swarm.db` or the network. The browser suite creates its own sessions in fresh browser contexts and refreshes `docs/screenshots/`.

## Suites

| File | Count | Covers |
|---|---:|---|
| `tests/test_suite.py` | 22 | Reference arithmetic, deadline rules, partial stock, prompt-injected catalogue text, 60 brute-force optimality checks, UCP schema validation, ADK fixture run, OpenAPI contract, replanning, stale approval, stock outage, snapshot export, fault rollback, concurrent idempotent checkout and restart replay, interrupted-run recovery, owner isolation, approval invalidation by clock/price/outage, SSE resume, lock-free reads, security headers and health |
| `tests/test_parser.py` | 3 (23 sub-cases) | Local grammar: 10 accepted phrasings incl. Indian digit grouping and edits, 13 rejected unsafe or ambiguous ones, no mutation of previous constraints |
| `tests/test_ai_eval.py` | 17 | Scripted provider replies (fences, prose, refusals, nulls, hostile extra fields, 500s, timeouts, cooldown, consent) and ADK review-agent vetoes |
| `tests/test_routing.py` | 9 | Provider priority, 429 with `Retry-After`, offline fallback, NVIDIA isolation and backup-key rules, sanitized labels |
| `tests/e2e.py` | 12 checks | 7 viewports (360–1920 px), 2 full journeys, edit dialog persistence, mobile drawer keyboard, offline error copy |

## Latest results (18 December 2026, Windows 11, Python 3.14.10, Node 26.13.0, Chrome)

| Test ID | Feature | Expected result | Actual result | Status | Evidence |
|---|---|---|---|---|---|
| T-01 | Unit and integration suite | All pass | 51/51 in 2.06 s | PASS | `unittest discover -s tests` |
| T-02 | Regression: "minutes" no longer rejected | Parsed | Parsed. Fails on baseline commit | PASS | `test_parser.test_accepts`, e2e journey |
| T-03 | Regression: reads during a write | 200 within 2 s | 200. Baseline: `database is locked` after 5.7 s | PASS | `test_reads_proceed_while_a_writer_holds_the_lock` |
| T-04 | Regression: fenced or prose-wrapped model JSON | Accepted live | Accepted. 5 tests fail on baseline `routing.py` | PASS | `test_ai_eval` |
| T-05 | Security headers and DB health | Present / `ok` | Present / `ok` | PASS | `test_security_headers_and_health` |
| T-06 | Layout 360×740 … 1920×1080 | Plan visible, no overflow, named buttons, no console or HTTP errors | All 7 pass (a missing favicon 404 was found and fixed) | PASS | `tests/e2e.py` |
| T-07 | Journey 1440 px and 390 px | Replan ₹100 remaining, sell-out → ₹550 over and approval blocked, reset, typed edit ₹3,180, approve, **double-click** checkout → 3 receipts, reload keeps order, stock decremented once (80 → 40) | As expected | PASS | `tests/e2e.py` |
| T-08 | Structured edit | Budget 3,000 → "Budget exceeded", persists after reload | As expected | PASS | `tests/e2e.py` |
| T-09 | Keyboard | Escape closes drawer, Tab reaches buttons, visible focus ring | As expected | PASS | `tests/e2e.py` |
| T-10 | Network failure | Readable "Cannot reach the SWARM server" | As expected (baseline showed `TypeError: Failed to fetch`) | PASS | `tests/e2e.py` |
| T-11 | Lint and format | Clean | Ruff (E,F,W,I,B,UP,BLE,S) clean, Prettier clean, `tsc` clean | PASS | CI commands run locally |
| T-12 | Dependency audit | No known vulnerabilities | pip-audit: none; npm audit: 0 | PASS | `pip_audit -r requirements.lock`, `npm audit` |
| T-13 | Clean install from lock | Installs, `pip check` clean | 116 s, clean, 28/28 baseline tests in clean clone | PASS | fresh clone + venv |
| T-14 | Production build | Static export, no warnings | Built; the lock-file root warning was fixed | PASS | `npm run build` |
| T-15 | Windows launchers | Start healthy, stop only SWARM, no-op when stopped | START → healthy; STOP stopped SWARM's process, then reported none running | PASS | `START-SWARM.cmd`, `STOP-SWARM.cmd` |
| T-16 | Doctor | Ready / clear failures | Ready, plus port-in-use detection | PASS | `scripts/doctor.py` |
| T-17 | Packager secret scan | Refuses planted fake key, writes nothing | Refused, no archive | PASS | negative test |
| T-18 | Packaged ZIP | Extract → setup → start → tests → e2e → stop | New folder: setup 92 s, health ok (local), 51/51 tests, 12/12 browser checks, stop.py stopped only that server | PASS | [PROJECT_AUDIT.md §5](PROJECT_AUDIT.md#5-verification-results) |
| T-19 | Live OpenRouter Free | Correct interpretation | 1/7 then 4/7 answered correctly by the model; safe fallback every time | FAIL (quality), PASS (safety) | [AI_AGENTS.md](AI_AGENTS.md) |
| T-20 | Live Gemini / NVIDIA | — | No credentials available | BLOCKED | — |
| T-21 | Docker image build and run | Healthy container | Docker Desktop engine would not start on this PC | BLOCKED | `docker info` failed |
| T-22 | Compose file | Valid | `docker compose config --quiet` passes | PASS | — |
| T-23 | GitHub Actions workflow | Green | 4/4 jobs green on first push | PASS | [run 50201057753](https://github.com/Aamirbadar07/SWARM/actions/runs/50201057753) |
| T-24 | PostgreSQL path | Works | No PostgreSQL available | NOT TESTED | — |
| T-25 | macOS / Linux | Works | Linux: unit tests and browser tests pass in CI (Ubuntu). macOS not available | PASS (Linux) / NOT TESTED (macOS) | T-23 |

## Brief journey checklist

| # | Journey | Status | Where |
|---|---|---|---|
| 1 | First-time startup | PASS | T-13, T-15, T-18 |
| 2 | Onboarding (sample order on first visit) | PASS | e2e layout |
| 3–6 | Normal use, routes, forms, buttons | PASS | T-07, T-08 (single-page app; `/docs` and API routes covered by T-01) |
| 7–10 | Create, read, modify, delete | PASS for create/read/modify. Sessions are never deleted by design (history); demo reset covers cleanup | T-01, T-07 |
| 11–12 | Refresh and restart | PASS | reload in T-07; `test_retry` disposes DB connections and replays; interrupted-run recovery test |
| 13–15 | Invalid, empty, large inputs | PASS | 422 on bad JSON, missing rev, 1300-char message; empty message keeps constraints; parser rejects |
| 16–18 | Missing env vars, missing keys, provider failure | PASS | doctor, `test_no_consent`, `test_ai_eval` |
| 19–20 | Slow network, interruption | PASS (interruption, timeouts); slow network not throttled in-browser | T-10, provider timeouts |
| 21 | Duplicate submissions | PASS | double-click in T-07, `test_retry` |
| 22 | Cancellation | PASS by supersession: a new message cancels the effect of an older run | `test_resume_interrupted_plan`, revision checks |
| 23 | Simultaneous operations | PASS | 4 concurrent checkouts in `test_retry`; bench with a concurrent writer |
| 24–26 | Unexpected errors, provider down, recovery | PASS | fault rollback, fallback labels, interrupted-run recovery |
| 27 | Production build | PASS | T-14 |
