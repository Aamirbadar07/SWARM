# Contributing

1. Run `SETUP-SWARM.cmd --dev` (or install `requirements-dev.txt` into `.runtime`) and `npm --prefix frontend ci`.
2. Keep the offline path working: every change must pass without network access or API keys.
3. Before opening a pull request, run:

```powershell
.runtime\Scripts\python.exe -m ruff check . ; .runtime\Scripts\python.exe -m ruff format --check .
.runtime\Scripts\python.exe -m unittest discover -s tests
npm --prefix frontend run check ; npm --prefix frontend run format:check ; npm --prefix frontend run build
.runtime\Scripts\python.exe tests\e2e.py     # with SWARM running in local mode
```

Ground rules:

- Money is integer paise. Never use floats for amounts.
- Models may only produce a `Request`. Do not give a model access to prices, stock, approval or checkout.
- A bug fix comes with a test that fails without it.
- If you change an endpoint, regenerate `shared/openapi.json` (the command is in `test_openapi_contract_is_current`).
- Never commit `.env`, keys, databases or `.runtime`. Use fictional data only.
- Update `CHANGELOG.md` and the relevant page in `docs/`.
