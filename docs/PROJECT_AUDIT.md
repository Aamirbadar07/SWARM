# SWARM project audit

> Historical project document. For current features and setup see the [release guide](../README.md).

Audit date 18 December 2026. Baseline is git tag `baseline` (the project exactly as received in `SWARM-Windows.zip`). The scale and weights come from the audit brief: 0–2 broken, 5–6 functional prototype, 7 good student project, 8 strong portfolio project, 9 polished professional, 10 exceptional and independently verified.

## 1. What SWARM is

SWARM is a sandbox procurement assistant for event organisers. A user describes an order, for example "refreshments for 50 people under ₹5,000 before 4 PM". SWARM extracts the constraints, reads three fictional merchant catalogues, computes the **provably cheapest** split cart including per-merchant delivery fees, explains it against the best single-store quote, and requires an explicit, digest-bound approval before an idempotent sandbox checkout. Language understanding is optional (OpenRouter Free, Gemini via Google ADK or NVIDIA). Prices, stock, totals and checkout never depend on a model.

Stack: FastAPI and Pydantic, SQLAlchemy Core on SQLite (PostgreSQL-ready), a Next.js 16 static export with React 19 and strict TypeScript, Google ADK 2.17, httpx and jsonschema. Real Python and npm lock files are present.

## 2. Baseline evaluation (before any change)

Evidence gathered: full source read, 28/28 unit and integration tests run (`unittest`, about 1.7 s warm; the first cold run in OneDrive took 15 s), clean `npm ci`, `tsc` and production build, the live server exercised with curl and the in-app browser at 1440 px and 375 px, and a reproduced parser defect.

| Category | Weight | Score | Evidence |
|---|---:|---:|---|
| Core functionality | 15 | 8.0 | Reference scenario reproduced live (₹3,900, saves ₹800). Replan, stock outage, approval and checkout work end to end. Parser false positive: "deliver in 30 minutes" is rejected because `nuts?` matches inside "mi**nut**es". |
| Code quality | 10 | 6.0 | Compact and mostly clear. React state setters are aliased to misleading names (`set`, `lock`, `type`, `warn`, `edit`, `open`). 840-line single component. GET handlers mutate state. Ruff is not installable from the shipped environment. |
| Architecture | 8 | 7.0 | Clean split: `engine` (pure solver and validator), `merchants` (adapters), `routing` (provider failover), `main` (session aggregate). One JSON aggregate per session under a write lock is simple and correct but couples reads to writes. |
| UI/UX | 10 | 7.5 | Restrained, distinctive design. Responsive at 375 and 1440 px with no horizontal overflow. Gaps: an unlabeled icon-only button, raw `TypeError: Failed to fetch` or `SyntaxError` text on errors, no Escape or backdrop on the mobile drawer, and a profile chip that suggests an account where none exists. |
| AI and agents | 10 | 5.0 | Real provider routing with consent flags, cooldowns, Retry-After and sanitized errors. Deterministic core is a strong design choice. But only one live OpenRouter run is recorded, model replies wrapped in code fences are treated as outages and reported as "unavailable", the ADK SequentialAgent is deprecated, and there is no evaluation suite. |
| Backend and API | 8 | 7.0 | Strict validation (422 on bad JSON, missing rev, oversize text), owner isolation (404), Origin and Host guards (403), idempotent checkout, atomic rollback. Weak points: every GET (and every 120 ms SSE poll) takes the SQLite write lock and rewrites the row; the health check does not touch the database. |
| Security and privacy | 8 | 7.0 | HTTP-only SameSite cookie, DNS-rebinding guard, no secrets in the repo, provider errors sanitized. The **packaged** `Start-SWARM.cmd` silently enables OpenRouter when a key exists in the environment, so user text leaves the machine without in-app opt-in. Missing `nosniff`, `Referrer-Policy` and CSP headers. |
| Performance | 6 | 6.5 | Never measured before this audit. JavaScript bundle about 1.09 MB uncompressed, including a `motion` dependency used only for a no-op animation (opacity 1 to 1). Write lock on every read. |
| Testing | 8 | 7.0 | 28 meaningful tests including 60 brute-force optimality comparisons, concurrency, rollback and replay. Browser scripts exist but are manual and need Playwright, which is missing from the shipped runtime. No CI. Docs claim 17 and 23 tests. |
| Scalability and maintainability | 5 | 5.0 | In-process background tasks, whole-session JSON blobs, exponential subset enumeration (correct for three stores). Documented honestly. |
| Deployment readiness | 4 | 4.0 | The zip ships a virtual environment tied to `C:\Python314` on the author's PC, so it does not run on another machine. The venv has no pip, so the README's install command fails on it. No setup script. Docker build never executed. |
| Documentation | 3 | 5.0 | Honest but terse and inconsistent: ports 8765, 8766 and 8770; test counts 17 and 23; no API, troubleshooting or project-structure sections. |
| Innovation and product value | 3 | 7.0 | Exact optimiser, digest-bound approval and idempotent split checkout are uncommon in student agent projects. |
| Recruiter impression | 2 | 6.0 | Strong engineering signals buried under thin presentation and a non-portable download. |
| **Weighted total** | 100 | **65.7** | Functional prototype bordering on good academic project. |

## 3. Issue register

Status values: FIXED (verified by the evidence given), DOCUMENTED (accepted limitation, stated in the README), OPEN.

| ID | Sev | Issue | Root cause | Fix applied | Verification | Status |
|---|---|---|---|---|---|---|
| I-01 | P1 | Distributed zip cannot run on any other PC | `.runtime` venv bundled with an absolute `home = C:\Python314` and no pip | Release ZIP no longer ships `.runtime`. `SETUP-SWARM.cmd` finds Python 3.12+, builds the venv and installs `requirements.lock`; `START-SWARM.cmd` runs it on first launch | ZIP extracted to a new folder: setup 92 s, 51/51 tests, 12/12 browser checks (T-18) | FIXED |
| I-02 | P1 | Packaged launcher sends requests to OpenRouter without in-app opt-in | `package_windows.py` rewrote `Start-SWARM.cmd` to `SWARM_MODE=auto` | Rewriting packager deleted. `START-SWARM.cmd` never sets a mode (default local). AI only through `START-SWARM-AI.cmd` or a user-written `.env` | Release copy health: `"mode":"local","providers":[]` | FIXED |
| I-03 | P2 | Valid requests mentioning "minutes", "donuts" or "coconut" are rejected | Unanchored `nuts?` in the unsupported-terms regex | Word boundaries on unsupported terms and the time cue | `test_parser` (23 cases) fails on baseline, passes now | FIXED |
| I-04 | P2 | Every GET and SSE poll takes the write lock and rewrites the session | `read()` reused the `edit()` transaction | Read-only `load()`; lock only for a stale planning run, re-checked under the lock; SQLite WAL | `test_reads_proceed_while_a_writer_holds_the_lock` (baseline: "database is locked" after 5.7 s); read p95 under writes 110→7 ms | FIXED |
| I-05 | P2 | Raw `TypeError` / `SyntaxError` shown on network or non-JSON errors | `api()` assumed a JSON body | Network and 5xx messages in plain language; tolerant JSON parse | e2e "network failure" check | FIXED |
| I-06 | P2 | Model replies in Markdown fences counted as outages ("unavailable") | Strict `json.loads` on raw content | `unwrap()` extracts the JSON object; ValidationError and similar reported as "invalid response" | 5 `test_ai_eval` cases fail on baseline routing, pass now | FIXED |
| I-07 | P2 | Missing `nosniff`, `Referrer-Policy`, CSP | Not set in middleware | Headers added; CSP `default-src 'self'`, `frame-ancestors 'none'` | `test_security_headers_and_health`; e2e reports no CSP console errors | FIXED |
| I-08 | P2 | `motion` adds bundle weight for a no-op animation | `initial` and `animate` both opacity 1 | Removed with `tailwindcss` and `@tailwindcss/postcss` (30 packages) | Initial JS gzip 217.1→180.6 KiB | FIXED |
| I-09 | P2 | No CI; lint missing; dev tools in the runtime lock | Never set up | `requirements-dev.txt`, `pyproject.toml` (Ruff), GitHub Actions workflow (Windows + Ubuntu, audits, e2e) | First run on GitHub green: 4/4 jobs ([run](https://github.com/Aamirbadar07/SWARM/actions/runs/50201057753)) | FIXED |
| I-10 | P2 | Health OK with an unusable database | `/api/health` never queried the DB | `SELECT 1`; 503 `database: unavailable` on failure | `test_security_headers_and_health` | FIXED |
| I-11 | P3 | Unlabelled close button; drawer ignores Escape | Missing `aria-label`, key handler | Labels, `aria-expanded`, Escape handler | e2e "mobile drawer" and labelled-buttons checks at 7 widths | FIXED |
| I-12 | P3 | Docs disagree on ports and test counts | Edits not propagated | Docs rewritten; port 8765 (AI launcher 8766); counts taken from test runs | Second-pass grep (section 7) | FIXED |
| I-13 | P3 | History loads every session | No limit | Limited to 50 newest | Code review (no dedicated test) | FIXED |
| I-14 | P3 | Next.js warns about an unrelated lock file | Workspace root inference | `outputFileTracingRoot` | Build output has no warning | FIXED |
| I-15 | P3 | Profile chip implies a signed-in account | Decorative identity | Subtitle "Local demo" | Screenshots | FIXED |
| I-16 | P4 | ADK `SequentialAgent` deprecation warning | Upstream API change | Kept: the replacement cannot yet host an LLM sub-agent | README "Known limitations" | DOCUMENTED |
| I-17 | P3 | Layout shift when the first plan arrives (CLS 0.121) | Summary card inserted above Activity | Reserved empty summary card | CLS max 0.019 over 5 loads | FIXED |
| I-18 | P3 | No visible keyboard focus (WCAG 2.4.7) | No `:focus-visible` style | 3 px outline, light variant on dark panels | e2e asserts a solid outline on Tab | FIXED |
| I-19 | P4 | Favicon 404 (console error) | No icon in the app | `app/icon.svg` | e2e: no console errors at 7 widths | FIXED |
| I-20 | P4 | PowerShell 5.1 corrupts ₹ in request bodies | PS 5.1 does not send UTF-8 bodies | API docs use "INR"; troubleshooting entry | Example run returned 390000 paise | DOCUMENTED |
| I-21 | P4 | Start window said "did not start" after a normal stop | Launcher treated a killed server as a start failure | Message now "SWARM has stopped. If you did not stop it…" | Started on 8781, stopped with `stop.py`, message checked | FIXED |
| I-22 | P2 | No authentication beyond a per-browser cookie | Demo scope | None; must precede any hosting | SECURITY.md, DEPLOYMENT.md | DOCUMENTED |
| I-23 | P3 | In-process background tasks; one JSON blob per session | Demo scope | None | README "Known limitations" | DOCUMENTED |

No P0 issues were found. No exposed credential was found in the repository or the original ZIP. The live evaluation key came from the user's environment and was never printed or written.

## 4. Final evaluation (after changes)

Same scale and weights. Scores rise only where there is evidence in section 5.

| Category | Weight | Before | After | Why |
|---|---:|---:|---:|---|
| Core functionality | 15 | 8.0 | 9.0 | Parser defect fixed, both journeys verified in a browser at 1440 and 390 px from the packaged copy. Still fixture data. |
| Code quality | 10 | 6.0 | 7.5 | Strict Ruff ruleset clean, Prettier and TypeScript strict clean, honest names, no mutation on GET. The UI is still one large component. |
| Architecture | 8 | 7.0 | 7.5 | Reads separated from writes. The session blob and in-process tasks remain. |
| UI/UX | 10 | 7.5 | 8.5 | Plain-language errors, focus ring, Escape, labels, empty state, no layout shift, checked at 7 widths. No formal WCAG tool audit or screen-reader test. |
| AI and agents | 10 | 5.0 | 7.0 | 17 offline evaluation tests, opt-in live evaluation (5/7), fence and prose tolerance, honest failure labels. Gemini and NVIDIA never live; ADK agent deprecated. |
| Backend and API | 8 | 7.0 | 8.0 | Real health check, history limit, OpenAPI contract test, documented error semantics. |
| Security and privacy | 8 | 7.0 | 8.0 | Headers, opt-in AI in the release, secret-scanning packager, audits clean. No authentication; CSP needs `unsafe-inline`. |
| Performance | 6 | 6.5 | 8.0 | Measured before and after (section 6). |
| Testing | 8 | 7.0 | 8.5 | 51 automated tests and 12 browser checks, run from the release, and green in GitHub Actions on Windows and Ubuntu. |
| Scalability and maintainability | 5 | 5.0 | 5.5 | Lock-free reads, CI, contributor docs. Single-process design unchanged. |
| Deployment readiness | 4 | 4.0 | 7.0 | Portable setup verified from the ZIP. Docker image and PostgreSQL not run. |
| Documentation | 3 | 5.0 | 9.0 | Full set of setup, API, AI, testing, deployment, troubleshooting, security and audit docs, checked against the code. |
| Innovation and product value | 3 | 7.0 | 7.0 | Unchanged: the design was already the strong part. |
| Recruiter impression | 2 | 6.0 | 8.0 | Clear README, screenshots, measured claims, interview material. |
| **Weighted total** | 100 | **65.7** | **78.9** | Strong portfolio project, verified locally. |

**The 95/100 target was not reached.** Reaching it would need evidence this audit could not produce: authentication and a durable job queue, a live Gemini evaluation, the Docker image and PostgreSQL path run, and a formal accessibility audit with assistive technology. Each of those needs credentials, infrastructure or authorisation that were not available.

## 5. Verification results

Machine: Windows 11 Home, Python 3.14, Node 26.13. Full test matrix in [TESTING.md](TESTING.md).

| Check | Result | Status |
|---|---|---|
| `unittest` (repository) | 51 tests OK, 2.2 s | PASS |
| Ruff check and format, TypeScript strict, Prettier (frontend) | clean | PASS |
| `pip-audit`, `npm audit --omit=dev` | no known vulnerabilities, 0 vulnerabilities | PASS |
| Clean clone + fresh venv + `pip install -r requirements.lock` | 116 s, `pip check` clean, tests pass | PASS |
| **T-18 Packaged ZIP**: `scripts/package.py` → extract to a new folder → `SETUP-SWARM.cmd` → `START-SWARM.cmd` (PORT 8780) | 106 files, 0.65 MB. Setup 92 s (new venv, py 3.14). Doctor "ready". Health `database: ok`, `mode: local`, no providers | PASS |
| Unit tests inside the extracted copy | 51 OK | PASS |
| `tests/e2e.py` against the extracted copy | 12/12 | PASS |
| `scripts/stop.py 8780` from the extracted copy | stopped only that server; 8765 untouched | PASS |
| Packager secret scan (planted fake key) | refused, no archive written | PASS |
| `docker compose config --quiet` | valid | PASS |
| Docker build and run | engine did not start | BLOCKED |
| GitHub Actions (pushed to a private repo with authorisation) | frontend, backend Windows + Ubuntu, e2e: 4/4 green ([run](https://github.com/Aamirbadar07/SWARM/actions/runs/50201057753)) | PASS |
| PostgreSQL path, macOS | not available | NOT TESTED |
| Live Gemini, live NVIDIA | no credentials | BLOCKED |
| Live OpenRouter Free (7 cases, opt-in) | run 1: 4/7, run 2: 5/7 ([AI_AGENTS.md](AI_AGENTS.md)) | PASS (measured) |

## 6. Performance

Method: `scripts/bench.py` against a local-mode server started from the `baseline` tag and from this version, on the same laptop, one after the other. 20 plan requests, then 200 idle session reads, then 200 reads while a second client replans continuously. Bundle size from the production build output. Web Vitals from 5 cold loads in headless Chrome via Playwright (`PerformanceObserver`). Absolute numbers depend on this machine; the comparison is the point.

| Metric | Baseline | Now |
|---|---:|---:|
| Request → priced cart, p50 | 18.3 ms | 12.3 ms |
| Session read, idle, p50 / p95 | 2.4 / 4.0 ms | 1.5 / 1.8 ms |
| Session read during writes, p95 / max | 110.1 / 253.4 ms | 7.4 / 27.8 ms |
| Cold start to healthy | 1335 ms | 1168 ms |
| Initial-load JS, gzip (raw) | 217.1 KiB (679.5) | 180.6 KiB (582.2) |
| All JS, raw | 1084.5 KiB | 929.6 KiB |
| LCP median (local) | 204 ms | 192 ms |
| CLS worst of 5 | 0.121 | 0.019 |

## 7. Second-pass audit

A separate pass after the fixes, looking for regressions and for claims the evidence does not support:

- Re-ran every check from the packaged ZIP rather than the working folder (section 5). Found and fixed I-21.
- Grepped all docs for stale names, ports and counts (`Start-SWARM`, 8770, `browser.py`, `docs/DEMO.md`, "17 tests", "23 tests"). None left outside this audit's baseline section and the original brief.
- Checked doc claims against code: cookie flags, cooldowns (300 s / `Retry-After`), Docker user and healthcheck, compose binding, demo controls in deployed mode, grammar case counts (corrected from 24 to 23 cases).
- Confirmed that no test was marked PASS without being run, and that blocked items say BLOCKED or NOT TESTED.
- Not covered: an independent reviewer (both passes were by the same auditor), screen-reader testing, and load beyond one concurrent writer.

## 8. Recovery

The original project is preserved as git tag `baseline` and as the untouched `SWARM-Windows.zip` in Downloads. `git diff baseline` shows every change.
