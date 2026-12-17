Read docs/BUILD_BRIEF.md and PROGRESS.md. Keep the offline tests passing. Never enable real payments, expose secrets, publish or bill without authorization.

Checks before finishing: `.runtime\Scripts\python.exe -m ruff check .`, `.runtime\Scripts\python.exe -m unittest discover -s tests`, `npm --prefix frontend run check`, and `.runtime\Scripts\python.exe tests\e2e.py` against a running local server. Details are in CONTRIBUTING.md.
