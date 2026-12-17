# SWARM — event procurement sandbox

Plan vegetarian refreshments across three fictional stores, compare all eligible carts, then approve one sandbox checkout. The offline demo runs without API credentials after installation.

![SWARM desktop](docs/plan-1440.png)

## Run on this PC

Open Start-SWARM.cmd in this folder, then visit http://127.0.0.1:8765. If the server is already running, use the URL directly. Keep the terminal open. Ctrl+C stops it. Use a new private browser window for a fresh sample, or choose New procurement and Try sample. No real orders or payments are possible.

Read [the 90-second demo](docs/DEMO.md), [architecture](ARCHITECTURE.md), [protocol evidence](docs/UCP.md), [limitations](PROGRESS.md) and [original brief](docs/BUILD_BRIEF.md).

## Fresh checkout

Test environment was Windows, Python 3.14.10, Node 26.13.0 and Chrome. Run from the project root. The build outputs, virtual environment and database stay local. An internet connection is needed for clean installs.

PowerShell

~~~powershell
python -m venv .runtime
.runtime\Scripts\python.exe -m pip install -r requirements.lock
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
.runtime\Scripts\python.exe start.py
~~~

POSIX equivalent, untested

~~~sh
python3.14 -m venv .runtime
.runtime/bin/python -m pip install -r requirements.lock
npm --prefix frontend ci
npm --prefix frontend run build
.runtime/bin/python start.py
~~~

Use the project interpreter for the following checks. On Windows replace PY with .runtime\Scripts\python.exe and on POSIX with .runtime/bin/python.

~~~text
PY -m unittest discover -s tests -v
npm --prefix frontend run check
PY tests/browser.py
~~~

The browser test needs the local server running on 8765 and an installed Chrome. It uses temporary browser sessions and refreshes docs/plan-*.png. API reference is at /docs and shared/openapi.json. The SQLite schema initializes automatically. Rebuild the frontend after UI edits. Restart the server after backend edits.

## Optional Gemini mode

Only use this mode if authorized to send the request and prior constraints to Google and incur possible usage charges. Make a local .env from .env.example. Set SWARM_MODE=gemini, SWARM_ALLOW_MODEL=yes, GOOGLE_API_KEY and GEMINI_MODEL using a model identifier available to the account. Restart and use a fresh session. Do not commit keys, share them in chat or use personal data. Live calls are unverified. Structured edits go directly to the deterministic planner. To recover offline, restore local mode, restart and open a fresh private window.

## Deployment preparation

The container recipe uses a static frontend and FastAPI. Docker Compose needs a URL-safe DB_PASSWORD and is designed for localhost:8080 with a private PostgreSQL service. Container execution was not verified. Before any private Cloud Run trial configure SWARM_DEPLOYED=1, exact HTTPS APP_ORIGIN, DATABASE_URL using postgresql+psycopg, managed secrets, restricted ingress, authentication and retention. Follow https://cloud.google.com/run/docs/container-contract. Replace in-process jobs with durable workers before scaling. No deployment or public sharing is authorized by this guide.


## Free OpenRouter route and private Windows setup

The current workspace uses SWARM_MODE=auto and SWARM_ALLOW_OPENROUTER=yes with the existing OPENROUTER_API_KEY environment variable. A fresh checkout defaults to local. To reproduce auto mode set those flags in a private environment and provide the key outside the repository. Only the openrouter/free router is selected. The request sets prompt and completion price ceilings of zero and denies data collection by downstream endpoints. The selected model varies. Use fictional demo requests. Provider availability and free capacity are not guaranteed.

Double-click Start-SWARM-AI.cmd for an optional private session on port 8766. Enter only newly issued keys, confirm your own access tier and adjust the model IDs if needed. Blank Gemini and NVIDIA fields disable those routes. A blank OpenRouter field uses the environment key if checked. Close the session with Ctrl+C. Never paste credentials into the order form. The session launcher does not persist typed keys. The procurement messages themselves are saved locally.

Automatic mode tries enabled providers in order, Gemini via ADK, OpenRouter Free, NVIDIA, then labeled local rules for technical failures. Simple numeric edits and structured form changes run locally. Each remote attempt has a 15 second ceiling. Failures trigger per-process cooldowns including numeric Retry-After values. Missing details may require clarification rather than failover. The Activity panel identifies interpretation source. Gemini and NVIDIA do not have a SWARM-enforced zero-cost guarantee. Keep them disabled unless you have verified the billing setup.

For offline browser regression tests run start.py with SWARM_MODE=local in the process environment. Automatic mode starts with a blank request to avoid unsolicited external calls.
An optional second NVIDIA credential in the private launcher is used only after an authentication rejection (HTTP 401). Rate limits trigger a provider cooldown. Neither NVIDIA field is written to disk by the launcher.
