# SWARM project audit

Audit date 18 December 2026. Baseline is git tag `baseline` (the project exactly as received in `SWARM-Windows.zip`). The scale and weights come from the audit brief: 0–2 broken, 5–6 functional prototype, 7 good student project, 8 strong portfolio project, 9 polished professional, 10 exceptional and independently verified.

## 1. What SWARM is

SWARM is a sandbox procurement assistant for event organisers. A user describes an order, for example "refreshments for 50 people under ₹5,000 before 4 PM". SWARM extracts the constraints, reads three fictional merchant catalogues, computes the **provably cheapest** split cart including per-merchant delivery fees, explains it against the best single-store quote, and requires an explicit, digest-bound approval before an idempotent sandbox checkout. Language understanding is optional (OpenRouter Free, Gemini via Google ADK or NVIDIA). Prices, stock, totals and checkout never depend on a model.

Stack: FastAPI and Pydantic, SQLAlchemy Core on SQLite (PostgreSQL-ready), a Next.js 16 static export with React 19 and strict TypeScript, Google ADK 2.17, httpx and jsonschema. Real Python and npm lock files are present.

## 2. Baseline evaluation (before any change)

Evidence gathered: full source read, 28/28 unit and integration tests run (`unittest`, 15 s), clean `npm ci`, `tsc` and production build, the live server exercised with curl and the in-app browser at 1440 px and 375 px, and a reproduced parser defect.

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

Status values: OPEN, FIXED (verified), DOCUMENTED (accepted limitation).

| ID | Sev | Issue | Root cause | Fix applied | Verification | Status |
|---|---|---|---|---|---|---|
| I-01 | P1 | Distributed zip cannot run on any other PC | `.runtime` venv bundled with an absolute `home = C:\Python314` and no pip | _pending_ | | OPEN |
| I-02 | P1 | Packaged launcher sends requests to OpenRouter without in-app opt-in | `package_windows.py` rewrites `Start-SWARM.cmd` to `SWARM_MODE=auto` | _pending_ | | OPEN |
| I-03 | P2 | Valid requests mentioning "minutes", "donuts" or "coconut" are rejected | Unanchored `nuts?` in the unsupported-terms regex | _pending_ | | OPEN |
| I-04 | P2 | Every GET and SSE poll takes the database write lock and rewrites the session | `read()` reuses the `edit()` transaction | _pending_ | | OPEN |
| I-05 | P2 | Raw `TypeError` / `SyntaxError` shown to users on network or non-JSON errors | `api()` assumes a JSON body; errors stringified with their class name | _pending_ | | OPEN |
| I-06 | P2 | Model replies in Markdown fences are treated as outages and labelled "unavailable" | Strict JSON parse; no failure reason for invalid output | _pending_ | | OPEN |
| I-07 | P2 | Missing `X-Content-Type-Options`, `Referrer-Policy`, CSP | Not set in middleware | _pending_ | | OPEN |
| I-08 | P2 | `motion` dependency adds bundle weight for a no-op animation | `initial` and `animate` both opacity 1 | _pending_ | | OPEN |
| I-09 | P2 | No CI; lint tool missing from the environment; dev tools in the runtime lock | Never set up | _pending_ | | OPEN |
| I-10 | P2 | Health check reports OK with an unusable database | `/api/health` never queries the DB | _pending_ | | OPEN |
| I-11 | P3 | Mobile menu close button has no accessible name; drawer ignores Escape | Missing `aria-label` and key handler | _pending_ | | OPEN |
| I-12 | P3 | Docs disagree on ports and test counts | Edits not propagated | _pending_ | | OPEN |
| I-13 | P3 | History endpoint loads every session the owner ever created | No `LIMIT` | _pending_ | | OPEN |
| I-14 | P3 | Next.js build warns about an unrelated lock file outside the project | Workspace root inference | _pending_ | | OPEN |
| I-15 | P3 | Sidebar profile chip implies a signed-in account | Decorative identity | _pending_ | | OPEN |
| I-16 | P4 | ADK `SequentialAgent` deprecation warning | Upstream API change in ADK 2.x | _pending_ | | OPEN |
