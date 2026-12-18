# Status · 18 December 2026

Version 1.1.0 after an engineering audit. The local sandbox demo is verified on Windows 11. Start it with `START-SWARM.cmd` and open http://127.0.0.1:8765. Baseline, issue register and results are in docs/PROJECT_AUDIT.md.

## Verified

- 51 unit and integration tests pass, including 60 seeded brute-force optimality comparisons.
- 12 browser checks pass across 7 viewports (360 to 1920 px), plus 2 full journeys.
- Ruff, TypeScript strict, Prettier, `pip-audit` and `npm audit` are clean.
- A clean install from requirements.lock works, and so does setup from the release ZIP into a new folder.
- Live OpenRouter Free evaluation: 5 of 7 cases matched. The prompt injection never changed a budget.

## Not verified

- Docker build and run (Docker Desktop engine would not start), PostgreSQL, live Gemini and NVIDIA (no keys), macOS.

GitHub Actions passed on the first push (private repository, 18 Dec 2026): backend on Windows and Ubuntu, frontend and browser tests.

## Limits

Fixture data, a narrow local grammar, no real payments, no authentication beyond a per-browser cookie, and in-process background tasks. See ROADMAP.md.
