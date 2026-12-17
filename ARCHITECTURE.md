# Design and trust boundaries

~~~mermaid
flowchart TD
 UI["Next.js static UI"] --> API["FastAPI session coordinator"]
 API --> Rules["Local grammar or form"]
 API --> ADK["Optional ADK intake and constraint review"]
 Rules --> Discovery["Concurrent catalog reads"]
 ADK --> Discovery
 Discovery --> Compare["Filter stock and arrival"]
 Compare --> Engine["Enumerate store combinations"]
 Engine --> Check["Independent validation"]
 Check --> Plan["Revision and SHA-256 digest"]
 Plan --> Review["Explicit approval"]
 Review --> Settle["Revalidate and commit"]
 Settle --> DB["SQLite transaction"]
~~~

Each browser owner has an opaque HTTP-only cookie. Each procurement session has a separate inventory universe. This enables reproducible demos. It does not model competing buyers across sessions. Catalog instances share code and use separate state in-process. Run independent read-only fixtures with MERCHANT_ID set to A, B or C and python -m uvicorn merchants.catalog:app --port 8801, changing ports per instance. Each exposes /catalog and /.well-known/ucp. The main demo does not call those standalone processes.

The coordinator assigns a revision, checks that revision before updates and records run events. SSE uses the session path and run query parameter plus Last-Event-ID. Polling recovers dropped streams. Discovery uses concurrent in-memory adapter calls with a timeout and skips offline stores. Local grammar supports the documented cases. Gemini mode uses an ADK requirements agent and a deterministic ADK review agent. Prices, inventory, validation and checkout remain outside the model.

## Optimality

All amounts use integer paise. Each category consists of interchangeable units. Under fixed fees and independent stocks, enumerate all seven nonempty merchant subsets. With a fixed subset, taking cheapest eligible available units first minimizes the variable cost per category by exchange. An optimum's actual subset is enumerated. Using fewer merchants can only reduce its fixed fee. Compare results by total, merchant count, latest arrival and SKU. No pack sizes, minimum orders or cross-category constraints. Complexity grows exponentially in store count.

## Checkout

~~~mermaid
sequenceDiagram
 participant U as User
 participant A as API
 participant D as Session store
 U->>A: Approve revision and digest
 A->>D: Recompute and save approval
 U->>A: Confirm using idempotency key
 A->>D: Lock and revalidate
 D->>D: Reserve all lines and save receipts
 D-->>A: Commit or roll back together
 A-->>U: Original receipts on replay
~~~

The single aggregate stores messages, current quote, book versions, approval, events and receipts. SQLite BEGIN IMMEDIATE or PostgreSQL row locks serialize mutation. One order per session. Stock changes remain private to the write transaction until commit. No distributed partial confirmations exist here. Approval binds the entire price book and expires on changes or demo clock advance. The demo clock is manually advanced, never real time. Old plans and event lists are replaced, so this is not a complete audit trail.

