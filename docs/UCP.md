# Protocol evidence • 18 December 2026

Pinned schema version 2026-01-23. The discovery route on merchants.catalog returns metadata with empty service and payment maps. The test validates the ucp object using business_schema and checks missing services fails. No checkout service is advertised.

GET /api/plans/{session}/ucp/{merchant} is a custom read-only export of a computed cart. Each payload passes local JSON Schema validation before return. The tests sum the three totals and reject a nonnumeric quantity. Subtotals and fulfillment fees are in INR paise. A completed snapshot reflects a local sandbox receipt only.

Official schema snapshots in shared/ucp use the source URL in each $id. Source metadata https://ucp.dev/2026-01-23/schemas/ucp.json and checkout https://ucp.dev/2026-01-23/schemas/shopping/checkout.json. Local registry resolves the referenced types used by these fixtures. See https://ucp.dev/specification/overview/ for discovery. No interoperability, capability negotiation, signed transport, checkout mutation, external testing or certification claimed.

## Other integration references

Google ADK Python 2.17.0 and its installed signatures were checked against the runner fixture. See https://google.github.io/adk-docs/get-started/python/ and https://ai.google.dev/gemini-api/docs/models. The offline callback supplies a test model response before any provider request. No hosted model was invoked. FastAPI static serving follows https://fastapi.tiangolo.com/tutorial/static-files/ and the Next.js build uses https://nextjs.org/docs.

