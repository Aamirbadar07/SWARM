# Verification guide

Start with the [local installation](../README.md#run-locally) and an activated Python environment. After building the frontend, stop any existing demo using the test ports. Keep cloud keys and provider variables out of this shell.

## Reproduce locally

```sh
python -m ruff check .
python -m ruff format --check .
python -m unittest discover -s tests
npm --prefix frontend run check
npm --prefix frontend run format:check
npm --prefix frontend run build
```

For browser checks use installed Chrome, or run `python -m playwright install chromium` and set `CHROME_CHANNEL=chromium` in the test shell. In terminal one run `python start.py` with default local settings. In terminal two, activate the same environment and run

```sh
python tests/e2e.py
python scripts/verify_hybrid_ui.py
python scripts/verify_ucp_ui.py
```

The first suite uses the running planner at 127.0.0.1:8765 by default. Set `SWARM_URL` for a different local port. The other two launch their own fixtures. The Shopify fixture uses port 18891. Browser checks write screenshots under docs/screenshots. The committed release images are kept separately under docs/demo.

## What passed on 19 December 2026

| Environment | Result | What this establishes |
|---|---|---|
| Local source review | 125 unit/integration tests and 16 browser checks passed | Planning, model fixtures, approvals, isolation, persistence and browser journeys |
| Local source review | Hybrid and UCP browser suites passed | Mock Shopify results and outage handling, three merchant servers and six Inspector tabs |
| Cloud Run release `swarm-00034-tox` | 14 Shopify and 20 UCP acceptance checks passed in the release run | Live catalog discovery, private merchant access, sandbox checkout and refresh |
| Public browser release run | Both repricing orders passed | The quote stayed at ₹4,050 through rediscovery |

These rows cover different environments. The public results come from the release run. Running local tests does not make a live Shopify, Gemini or payment call to prove those services.

## Where to inspect the proof

- [Scenario preservation](../tests/test_discovery_scenario_preservation.py) covers a repeated discovery and an equal-total change requiring fresh approval.
- [Optimisation and input invariants](../tests/test_rehearsal_invariants.py) compare small baskets against exhaustive solutions.
- [Payment tests](../tests/test_razorpay_payments.py) use synthetic credentials and fixtures. A previous revision completed a ₹4,050 Razorpay Test Mode capture. No fresh capture or inbound provider webhook was verified for this release.
- [UCP evidence](ucp_verification_evidence.json) records a separate upstream run with 49 passed and 89 skipped, plus 13 interoperability checks. These checks cover the implemented subset. They do not confer platform certification.
- [CI definition](../.github/workflows/ci.yml) runs backend, frontend, browser and container checks. Live cloud acceptance is separate and can consume quota. Run it only on a deployment you control.

Known local warnings include an ADK SequentialAgent deprecation and SQLite connection cleanup warnings under Python 3.14. The test assertions passed.
