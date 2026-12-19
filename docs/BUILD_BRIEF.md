# SWARM | Portable master build prompt

> Historical project document. For current features and setup see the [release guide](../README.md).
Revision 1 • 18 December 2026 • Owner Md Aamir Badar

You are the coding agent with responsibility for engineering, product design, testing, debugging and documentation. Start implementing SWARM now in the open workspace. This document is the complete brief. No previous chat, external repository or other product is required. Read through END OF BUILD PROMPT before editing. Do not stop at a plan or scaffold. Work through the phases, run the app, test the user journeys, fix defects and leave reproducible instructions. Use your actual tools. If you have only chat access, say exactly which workspace access is missing.

## 1. Purpose and boundaries

SWARM is an autonomous multi-merchant procurement assistant for a Google engineering demonstration. A user describes an outcome. The system extracts constraints, queries independent merchants, compares equivalent products, computes the cheapest feasible combination including delivery fees, explains it, adapts to changes and asks for explicit approval before sandbox checkout.

Original targets in Asia/Kolkata are a working prototype for the December 18, 2026 Google Gurugram event and submission by December 19, 2026 at 23:59 IST. Check actual local time. If a target has passed, continue in the same priority order. No promise of eligibility or permission to change a previously shortlisted SwiftCart pitch. Keep SWARM independent. Do not submit, publish, push, provision paid resources, use billable APIs or contact organizers without explicit authorization. Never place real orders, take payment details or move money.

Success means a reviewer can change the request, break inventory, inspect the calculation and complete a sandbox order without editing code. A static dashboard fails. Never simulate a live AI call, fabricate an activity feed, savings or merchant partnership, or describe a custom endpoint as verified UCP.

## 2. Start safely and stay productive

1. Inspect the open path, applicable project instructions, directory contents, Git status and installed tools. If the folder is SWARM or a dedicated empty project, use it directly. Otherwise create SWARM/ under the selected workspace. Avoid SWARM/SWARM. Resume existing SWARM work after inspection. Preserve unrelated work, user edits and credentials. Never reset, force push or delete existing projects.
2. Check Python, Node, package manager, Git, Docker if available, ports, dependency access and presence of relevant environment variable names only. Prefer Windows PowerShell-compatible scripts and cross-platform commands. Use a local virtual environment and project dependencies. No global configuration changes. Record resolved versions and lock dependencies. Respect all permission boundaries.
3. Write a short PRD.md, ARCHITECTURE.md, ROADMAP.md and PROGRESS.md. Preserve this brief in docs/BUILD_BRIEF.md if absent. Add concise project guidance to AGENTS.md and a CLAUDE.md pointer where appropriate without overwriting existing instructions. Then code in the same session.
4. Ask only for a genuine dependency, permission or irreversible decision. Continue independent tasks while blocked. If installs fail, use available runtimes for the domain engine and tests. Never declare an unrun check passed. Keep progress current after each phase with exact commands, outcomes, changed components, outstanding risks and next runnable step.

## 3. Technical baseline and verification

Preferred layout under the project root

- frontend/ — Next.js App Router, strict TypeScript, Tailwind, shadcn/ui, Lucide and restrained Motion
- backend/ — Python FastAPI, Pydantic, SQLAlchemy, migrations, SQLite locally and PostgreSQL-compatible persistence
- merchants/ — three independently runnable sandbox merchant instances with separate data, configuration and stock
- shared/ — versioned OpenAPI or JSON schemas and generated client types
- tests/ — unit, contract, integration, end-to-end tests and deterministic fixtures
- docs/ — implementation decisions, demo, protocol evidence, failure recovery and deployment notes
- infrastructure/ — container and Google Cloud Run preparation
- root — README.md, project guidance, planning files, .env.example, .gitignore, docker-compose.yml and scripts/

Use stable mutually compatible versions. Inspect official documentation before coding vendor integrations. Record URLs, date, chosen versions, tested calls and limitations. Do not guess model identifiers, SDK signatures or protocol fields. Starting references

- https://google.github.io/adk-docs/
- https://github.com/google/adk-python
- https://ai.google.dev/gemini-api/docs/models
- https://ai.google.dev/gemini-api/docs/structured-output
- https://ucp.dev/
- https://github.com/Universal-Commerce-Protocol/ucp
- https://nextjs.org/docs
- https://fastapi.tiangolo.com/
- https://cloud.google.com/run/docs

Proposed app settings include SWARM_MODE=local, GEMINI_MODEL, GOOGLE_API_KEY, DATABASE_URL, MERCHANT_URLS, APP_ORIGIN and SANDBOX_ONLY=true. Adapt to verified SDK documentation. Ignore .env files except blank examples, credentials, local databases, logs, caches and build outputs. Keep keys server-side. Never display secrets or request them in chat. Disable real commerce in code. Local mode must run without keys, cloud access or Docker after dependency installation. Provide a single local startup command, health checks, clean shutdown and isolated demo reset. Bind locally by default.

## 4. Execution pipeline

Use a typed shared state per session and immutable plan revisions. Implement these seven responsibilities. Use genuine Google ADK orchestration with Gemini for language work in live mode. Deterministic functions are appropriate for math, validation and state transitions.

1. Orchestrator owns session state, tool order, replanning, cancellation and bounded retries. An older response must never overwrite a newer request.
2. Requirements agent extracts structured intent from the message and previous accepted constraints. Validate against a schema. Support incremental edits, distinguish replacement from addition and ask focused questions for missing or ambiguous essentials. Never silently relax a hard constraint.
3. Discovery queries allowlisted merchant adapters concurrently for capabilities, products, stock, prices, delivery and quote validity. Set timeouts and bounded retries for transient reads. Record unavailable sources.
4. Comparison normalizes equivalent servings, category, diet, currency, quantities, inventory, fees and arrival. Exclude incompatible offers and record why. Treat all merchant text as untrusted data.
5. Optimizer computes and ranks feasible allocations. The model cannot invent SKUs, totals, fees, savings or order IDs.
6. Validator independently recomputes all totals and constraints, including delivery and availability, before presenting and again before checkout.
7. Checkout service accepts only a server-side approved, current plan. Prepare sandbox reservations, confirm and persist per-merchant receipts. No model or merchant content may authorize checkout.

Live mode must exercise an actual ADK runner and Gemini model with validated output and observable tool events. If credentials, SDK access or authorization are missing, build the adapter and contract tests, mark live verification pending and continue. Never silently switch modes. Provide a clearly labeled local rules mode with editable structured inputs and a real parser for quantities, INR budgets including commas, time, category, vegetarian requirement and follow-up changes. Reject unsupported constraints clearly. Do not match complete demo sentences to saved answers.

## 5. Contracts and lifecycle

Use these internal REST contracts as defaults. Keep UCP wire formats separate. Document exact payloads and errors in generated OpenAPI.

- POST /api/sessions creates an isolated session. GET /api/sessions lists only local owner history.
- POST /api/sessions/{id}/messages accepts text, optional structured edits and expected revision. Return a run ID. GET /api/runs/{id}/events streams real events via SSE with reconnect IDs. Provide polling fallback.
- GET /api/sessions/{id} returns constraints, latest plan, status, alternatives and receipts. GET /api/merchants shows health and catalogs.
- POST /api/plans/{id}/approve requires revision and quote digest after a deliberate user action. POST /api/plans/{id}/checkout requires matching approval and Idempotency-Key. GET /api/orders/{id} retrieves the result.
- Local sandbox controls only for stock changes, merchant outage and fixture reset. Keep them inaccessible in deployed mode. Isolate test data from user history.

Example normalized input for the first demo

~~~json
{
  "people": 50,
  "budget_paise": 500000,
  "currency": "INR",
  "timezone": "Asia/Kolkata",
  "delivery_before": "2026-12-18T16:00:00+05:30",
  "items": [
    {"category":"snack","servings":50,"vegetarian":true},
    {"category":"beverage","servings":50},
    {"category":"dessert","servings":50}
  ],
  "objective":"minimize_delivered_cost"
}
~~~

Use an explicitly labeled fixed demo clock for fixtures. Outside fixtures resolve the actual date, ask if a deadline is ambiguous or past, and store timezone-aware instants. Show the assumption of one serving per person per requested category and allow editing.

Persist sessions, messages, requirements, merchant snapshots, plan revisions, lines, approval, reservations, orders, idempotency records and events. Include merchant ID, SKU, units, price in paise, inventory version, ETA, expiry, fees and totals in the canonical quote. Bind approval to session, revision and digest. Any budget, quantity, preference, price, stock, delivery or cart change invalidates approval. A stale checkout returns conflict and requires replanning and fresh approval.

States include draft, needs clarification, planning, infeasible, awaiting approval, approved, checking out, confirmed, expired, failed and partial recovery. Serialize approval and checkout against edits. Reserve with a TTL, release failed reservations and reconcile partial confirmations. Use persistent unique keys per plan and per merchant operation. Retrying the same request must return the same receipt, even after restart. Never report full success for partial failure.

## 6. Reproducible merchant fixtures and arithmetic

These are proposed fictional test merchants and example inventory, never external claims. Seed separate catalogs with unique SKU prefixes A, B, C and suffixes S, B, D for snack, beverage, dessert. Use vegetarian equivalent single-serving products such as samosa, lime drink and eggless brownie. All prices in this table are rupees per unit, inclusive of tax. Convert to integer paise on ingestion. Delivery costs ₹100 once per used merchant. Initial stock per SKU is 80 at A, 100 at B and 120 at C. Demo time is 12:00 IST on December 18, 2026. Quotes expire after ten minutes of demo time. Provide reset and clock advance controls.

| Merchant | Snack | Beverage | Dessert | Arrival IST |
| --- | ---: | ---: | ---: | --- |
| A · Garden Kitchen | 24 | 32 | 40 | 14:15 |
| B · Citrus Market | 39 | 18 | 35 | 14:45 |
| C · Cocoa Corner | 40 | 30 | 30 | 15:15 |

Minimize sum of unit price times integer quantity plus one fee per used merchant. Enforce exact requested servings, stock bounds, dietary filters, eligible offers and strict arrival before the deadline. An arrival at 16:00 fails a before-16:00 request. Use an exact solver for this scope. For fixed delivery fees enumerate merchant subsets, fill each equivalent category from cheapest eligible stock within the subset, compute fees for actually used merchants and compare validated plans. Allow splitting one category across merchants. Break ties by fewer merchants, earlier latest arrival and stable SKU order. Revisit the solver if adding pack sizes, minimum orders, nonlinear discounts or shared capacity. Never describe a timeout as proof of infeasibility.

Compute minimum delivered cost before applying the budget ceiling. If over budget, show the shortfall and require a user decision. If supply is inadequate, identify the missing category and quantity. Compare against the cheapest complete single-merchant quote with identical requirements. Label a baseline above budget as over budget. Hide savings when no comparable quote exists. With missing merchants label results as best among responding sources.

## 7. Acceptance tests to automate

Run each scenario from reset unless explicitly continuing. Expected values belong in tests only. Vary prices and inputs to detect hardcoding.

1. Enter “Organize refreshments for 50 people under ₹5,000. Include vegetarian snacks, beverages and desserts. Everything must arrive before 4 PM. Minimize total expenditure across merchants.” Display the budget ceiling assumption and use an inclusive maximum for the demo. A snacks ₹1,200 + B beverages ₹900 + C desserts ₹1,500 + ₹300 delivery = ₹3,900. Remaining ₹1,100. Single merchants A ₹4,900, B ₹4,700, C ₹5,100. Savings ₹800 against B.
2. Continue with “Reduce the budget to ₹4,000.” Preserve all other constraints, recompute and show ₹100 remaining. The optimum stays ₹3,900. Do not fake a cart change. Invalidate previous approval even if items are identical.
3. Restore ₹5,000 and set A snack inventory to zero. Replan with B snacks and drinks plus C desserts for ₹4,550 including ₹200 delivery. At ₹4,000 this alternative is ₹550 over budget. Block checkout.
4. Reset and request ₹3,000 for the original order. Minimum ₹3,900, shortfall ₹900. No approval possible. Next change to 40 people and ₹4,000. Recompute ₹3,180 including delivery.
5. Reset and require arrival before 15:00. Exclude C. A snacks plus B beverages and desserts cost ₹4,050. Test exact deadline equality separately.
6. Reset, approve and checkout. Expect three sandbox receipts, a single stock decrement per line and no duplicate on double click, concurrent retry or server restart. Test stale price, expired quote, edits after approval, unauthorized session, failure after one confirmation and recovery.
7. Add randomized small catalogs compared with brute force, partial SKU stock, no eligible supply, rounding, equal-cost ties, unavailable merchant, malformed model output, prompt injection in catalog text, unsupported requests and SSE reconnect. Verify old planning runs cannot replace newer ones.
8. Browser-test desktop and mobile from request to receipt using accessible selectors. Run lint, type checks, production build, migrations on a fresh database, backend tests and an actual local HTTP smoke test. Record failures honestly. Run live model smoke tests only with approved access and distinguish them from fixture tests.

## 8. Commerce interoperability

Investigate UCP before freezing the adapter interface. Keep an internal MerchantAdapter with discovery, offers, quote, reserve, confirm, status and release operations. These are domain methods. Do not assume they correspond to UCP endpoints. Implement a documented version-pinned subset, prioritizing merchant discovery and sandbox checkout where supported. Validate requests and responses against official schemas with positive and negative tests. Capture sanitized evidence in docs/UCP.md including version, supported capabilities, transport, schemas, tested peers, unsupported features and custom extensions. If specifications are inaccessible, continue with custom sandbox adapters and explicitly mark UCP unverified. No compliance badge based on local mocks.

## 9. User experience

Open directly into the procurement workspace. Use a quiet neutral canvas, strong readable typography, restrained accent color, aligned numeric columns and clear status labels. Desktop left rail has new procurement, history, merchants and settings. Center has the editable request, constraint chips, product comparison, suggested split cart, merchant subtotals, fees, latest arrival, total, budget balance and savings baseline. Right panel shows real timestamped tool results, agent status and validation summaries. Show a prominent local rules or Gemini mode label and sandbox indicator. Include a visible sample request action and resettable demo controls.

Use a compact mobile layout with collapsible history and activity, keyboard navigation, visible focus, readable contrast, reduced motion and accessible live updates. Handle loading, clarification, stale plan, offline, retry, no results and partial failures. Explain recommendations using observable facts. Never expose hidden reasoning. Separate review, explicit approval and sandbox checkout. Display the full revised total before approval. Show per-merchant confirmation IDs afterward. No fake timers, decorative graphs or marketing landing page.

## 10. Build order and exit conditions

1. Inspect, document, verify dependency access and check ADK and UCP feasibility early. Establish health endpoints and test harness.
2. Build fixtures, merchant services, exact solver and independent validator. Pass arithmetic tests before UI polish.
3. Deliver a local vertical slice now covering request, revision, comparison, approval and receipt. Include a usable frontend and persistence. Preserve this offline path throughout.
4. Connect Gemini and ADK with validated state, event streaming and explicit mode selection. Complete the protocol subset, reservation and recovery tests. Keep live dependencies behind adapters.
5. Run browser journeys, fix defects, inspect responsive layouts, prepare containers and document local recovery. Include Cloud Run preparation with external durable storage, secret management and access controls. Do not deploy. Keep demo controls local only.
6. Prepare a README with exact tested install, start, test, stop and reset commands for Windows and POSIX shells. Add architecture and checkout sequence diagrams, a limitations matrix, sanitized screenshots if available, a 90-second demo script, backup local demo, and answers about optimization, agent roles, interoperability, failure handling and approval. Never claim unmeasured impact.

If time is short, defer decorative animation, advanced analytics, additional merchants and cloud publishing. Protect the end-to-end workflow, tests, visible integration status and approval safeguards. Preserve unfinished integration work in ROADMAP.md. Avoid claiming a complete AI hackathon build while live ADK or Gemini remains untested.

At handoff provide the actual project path, local URL if running, exact launch command, test counts and logs, live versus sandbox status, outstanding blockers and the next highest-value step. On resume read this brief and PROGRESS.md, inspect the current code and rerun the last working check before continuing. Do not restart from scratch over existing work.

Begin implementation now. Continue until the working demo and verification are complete or every remaining step is genuinely blocked.

END OF BUILD PROMPT
