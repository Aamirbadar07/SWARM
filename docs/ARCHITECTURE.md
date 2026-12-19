# Trace an order through SWARM

The browser is a Next.js static export served by FastAPI. Open [page.tsx](../frontend/app/page.tsx) for session and planner state and [main.py](../backend/main.py) for server decisions. A client can request a change. The server owns the quote and validates transitions.

## 1. Translate the request

[Routing](../backend/routing.py) selects the configured intake. [Gemini and ADK](../backend/live.py) handle natural language and a deterministic constraint review. [Photo handling](../backend/media.py) checks uploads and removes metadata. The user can review extracted fields. The [local parser](../backend/engine.py) supports the reference scenario without an external model.

## 2. Compare complete orders

[Sandbox offers](../merchants/catalog.py) carry prices, stock, fees and arrival times. The [engine](../backend/engine.py) checks feasible allocations and recomputes totals using integer paise. A complete single-store quote is the comparison baseline when one exists. A cheaper unit price can lose once a delivery fee is included.

## 3. Reconcile merchant state

[UCP coordination](../backend/ucp_api.py) talks to independent [merchant servers](../merchants/ucp_server.py) through the [client](../backend/ucp_client.py). The [Inspector](../frontend/app/UcpInspector.tsx) exposes the exchange and verification evidence.

A catalog refresh once erased a simulated price increase. Session-specific changes now survive discovery while a new session starts from base offers. The [regression suite](../tests/test_discovery_scenario_preservation.py) checks both discovery orders, reset, isolation, real price changes and equal-total changes to approval-bound fields.

## 4. Bind approval and complete

The plan revision and digest identify what the user approved. Merchant checkout approval is a separate decision against current merchant totals. Changes invalidate stale consent. Duplicate completion must not create duplicate receipts. Independent merchants can partially complete, so review each result before retrying.

The standard flow uses simulated checkout. In the [operator Test Mode flow](../backend/payment_api.py), the server verifies the stored order and the provider response through the [Razorpay adapter](../backend/razorpay_service.py), then checks merchant state again. A changed quote after capture requires reconciliation. [Payment state](../backend/payment_store.py) and [session state](../backend/store.py) persist separately.

## 5. Keep live offers separate

[Shopify search](../backend/shopify_catalog.py) and the [basket comparison](../backend/basket_optimizer.py) feed the [shopping workspace](../frontend/app/ShopifyWorkspace.tsx). Live offers lead to seller pages. They cannot be submitted for simulated event fulfillment. The optional [read-only grocery adapters](LIVE_COMPARE.md) are disabled on the public demo.
