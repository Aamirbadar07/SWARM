# Status · 18 December 2026

Local sandbox demonstration verified. Use Start-SWARM.cmd or the project interpreter with start.py and open http://127.0.0.1:8765. The launcher uses the .runtime environment. Setup used uv with project-local cache after default cache write errors. See README.md for clean setup.

## Verification

- npm run build from frontend succeeded with static Next.js export. npm run check passed strict TypeScript.
- .runtime/Scripts/ruff check backend merchants tests start.py passed.
- .runtime/Scripts/python -m unittest discover -s tests -v passed 17 tests including 60 seeded brute-force comparisons, stale approvals, isolated sessions, fault rollback, duplicate confirmation, stock changes and reconnect replay.
- .runtime/Scripts/python tests/browser.py passed Chrome 1440 × 950 and 390 × 844. Covered budget change, stock outage, recovery, typed quantity, JSON snapshot, approval, confirmation and reload. Images saved under docs.
- docker compose config --quiet passed with a temporary validation variable. Docker build, PostgreSQL and Cloud Run were not exercised.
- Live HTTP health returned local mode with sandbox enabled. No Google credentials were detected. The ADK runner executed with a fixture. Its SequentialAgent emits a deprecation warning on pinned 2.17.0.

## Limits and next work

No verified live Gemini generation. Only local grammar or the structured form is dependable for this demo. The parser is deliberately narrow and may miss unsupported phrases. Check the visible constraints. The implementation uses custom CSS and Lucide rather than a component generator. No payment, public URL or external commerce. UCP covers metadata and checkout snapshot schema validation. The demo stores one aggregate per session and uses an atomic local transaction instead of remote reservations. No formal migration framework or historical quote archive. Demo time is fixed, session access is cookie-based, and restarted in-flight runs may require resubmission. See ROADMAP.md.


## Provider update

23 tests passed. Production frontend build and Ruff passed. A real OpenRouter Free test in Chrome interpreted 38 guests, INR 4500 and 17:00, returning a local cart of INR 3036. The 40-person edit stayed local and recalculated INR 3180. Empty-key GUI startup checked. NVIDIA and Gemini remain unverified live. Their credentials must be entered privately and each account's free access confirmed. Provider responses are never allowed to authorize purchases.
