# Planner API reference

For the full set of routes see the [OpenAPI document](../shared/openapi.json). The [UCP guide](UCP.md) covers checkout. The optional [Shopify](../backend/shopify_api.py) and [Test Mode](../backend/payment_api.py) routers are separate from the planner API. Interactive docs are local only.

Base URL `http://127.0.0.1:8765`. JSON in and out, money in integer **paise** (₹1 = 100), times in **minutes after midnight IST**. Live OpenAPI UI at `/docs`. The committed contract is `shared/openapi.json`, which `test_openapi_contract_is_current` keeps in sync.

## Access model

- The first response sets an HTTP-only, `SameSite=Strict` cookie `swarm` (opaque random owner id). Every session is scoped to it. Another browser gets `404 Session unavailable`, not `403`, so ids are not confirmed to exist.
- Requests with an `Origin` other than the app origin get `403 Invalid origin`. In local mode, requests whose Host is not `localhost`, `127.0.0.1` or `::1` get `403 Local access only` (DNS-rebinding guard).
- Every response carries `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `X-Frame-Options: DENY`. API responses are `Cache-Control: no-store`.

## Endpoints

| Method and path | Body / params | Success | Errors |
|---|---|---|---|
| `GET /api/health` | — | `{mode, controls, sandbox, database:"ok", providers}` | `503 {database:"unavailable"}` |
| `POST /api/sessions` | — | new session object | — |
| `GET /api/sessions` | — | up to 50 most recent sessions with messages: `{id,status,inputs,total}` | — |
| `GET /api/sessions/{id}` | — | full session object (read-only) | 404 |
| `POST /api/sessions/{id}/messages` | `{rev, message ≤1200 chars, fields?: Request}` | session in `planning` with a new `run` id | 409 stale `rev` or completed order, 422 invalid body |
| `GET /api/runs/{id}/events?run=` | header `Last-Event-ID` | `text/event-stream` of `{id,agent,message,at}`, then `event: done` | 404 |
| `POST /api/sessions/{id}/controls` | `{rev, kind: stock\|outage\|advance\|reset\|price\|fault, merchant, category, value}` | session (plan invalidated) | 403 when deployed, 409 stale |
| `GET /api/merchants?id=` | session id | price books for that session | 404 |
| `POST /api/plans/{id}/approve` | `{rev, digest}` | session `approved` | 409 stale, over budget, expired, or offers changed |
| `POST /api/plans/{id}/checkout` | `{rev, digest}` + header `Idempotency-Key` (1–128 chars) | session `confirmed` with `order.receipts` | 409 not approved, stale, already checked out with another key, or simulated fault (rolled back); 422 missing key |
| `GET /api/orders/{id}` | — | `{id,key,receipts,total}` | 404 no receipt |
| `GET /api/plans/{id}/ucp/{merchant}` | — | UCP 2026-01-23 checkout snapshot, schema-validated | 404 no quote for that merchant |

### `Request` (structured fields)

```json
{"people": 50, "budget": 500000, "deadline": 960,
 "categories": ["snack", "beverage", "dessert"], "vegetarian": true}
```

Bounds: people 1–10 000, budget 1–10¹⁰ paise, deadline 1–1440, 1–3 distinct categories, vegetarian must be true.

### Session statuses

`draft` → `planning` → `awaiting approval` | `infeasible` (over budget or insufficient stock) | `needs clarification` → `approved` → `confirmed`.

### Error format

FastAPI's standard `{"detail": "..."}` with a human-readable string for 4xx domain errors and a list for 422 validation errors. Unexpected server errors return a generic 500 with no internals. Planning failures are reported in the session's `error` field, and provider errors are reduced to fixed labels ("timed out", "rate limited (429)", "invalid response", …) so raw provider text, which might echo credentials, never reaches the client.

## Example (Windows PowerShell 5.1)

Use `INR` or `Rs` rather than `₹` here: PowerShell 5.1 does not send request bodies as UTF-8.

```powershell
$s = New-Object Microsoft.PowerShell.Commands.WebRequestSession
$h = @{ "Content-Type" = "application/json" }
$d = Invoke-RestMethod -Method Post http://127.0.0.1:8765/api/sessions -WebSession $s
$d = Invoke-RestMethod -Method Post "http://127.0.0.1:8765/api/sessions/$($d.id)/messages" -WebSession $s -Headers $h `
     -Body (@{ rev = $d.rev; message = "Refreshments for 50 people under INR 5,000 before 4 PM" } | ConvertTo-Json)
Start-Sleep -Milliseconds 300
(Invoke-RestMethod "http://127.0.0.1:8765/api/sessions/$($d.id)" -WebSession $s).plan.total   # 390000
```
