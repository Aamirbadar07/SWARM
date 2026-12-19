# Interview preparation

> Historical project document. For current features and setup see the [release guide](../README.md).

For Md Aamir Badar, B.Tech Electrical Engineering, IERT. Every statement below matches the code and the measured results in this repository. Do not add users, deployments or business impact: none exist.

## GitHub

**Description (under 350 characters):**
Sandbox event-procurement planner: describe an order in plain English, get the provably cheapest split cart across stores, approve a digest-bound plan, and check out idempotently. FastAPI + Next.js. Optional LLM intake (OpenRouter, Gemini ADK, NVIDIA) with local fallback; no model touches prices.

**Topics:** `fastapi` `nextjs` `typescript` `python` `multi-agent-systems` `llm` `google-adk` `openrouter` `optimization` `procurement` `idempotency` `sqlite` `playwright` `windows`

## Resume bullets

- Built SWARM, a full-stack procurement planner (FastAPI, Next.js, SQLAlchemy). An exact optimiser enumerates every store combination and an independent validator re-checks it, matching brute force on 60 randomized cases.
- Designed safe AI integration: models only fill a five-field schema, with consent flags, provider failover, cooldowns and labelled local fallback. Measured a free model live at 5/7 on a 7-case evaluation, including prompt-injection.
- Audited and hardened the project: fixed 10+ defects, added 51 automated tests, 12 cross-viewport browser checks and CI. Cut read latency under concurrent writes from 110 ms to 7 ms (p95) and initial JavaScript by 17%.

## LinkedIn project description

SWARM is a sandbox assistant for event procurement. You type something like "snacks, drinks and desserts for 50 people under ₹5,000 by 4 PM". SWARM turns it into structured constraints and finds the cheapest combination of three simulated stores, delivery fees included. It explains the saving against the best single store and only checks out after you approve that exact plan. Language models are optional and never control money: they can only fill in the request, and everything after that is deterministic and tested. I also ran a full engineering audit on it, covering performance measurements, accessibility, security headers, a Playwright suite across 7 screen sizes, and an honest live AI evaluation. Stack: Python, FastAPI, Next.js, TypeScript, Google ADK.

## 30-second introduction

"I built SWARM, a procurement planner for events. You describe what you need in plain language, and it finds the provably cheapest way to split the order across several stores, including delivery fees. The key design decision is that AI only reads the request. Prices, stock, approval and checkout are deterministic code with tests, so a model mistake or a prompt injection can't spend money."

## 2-minute technical explanation

"The backend is FastAPI with Pydantic models and SQLAlchemy Core, on SQLite locally with PostgreSQL support. A request goes through four stages.

First, **intake**: free text becomes a `Request` with guests, categories, budget, deadline and diet. That can be a narrow local grammar, or a model through OpenRouter's free router, Gemini through Google ADK, or NVIDIA. Each provider needs its own opt-in flag, gets a cooldown when it fails, and falls back to labelled local rules. Model output is validated against the schema, and extra fields are dropped.

Second, **planning**: with three stores there are seven non-empty subsets. For each subset, I fill every category from the cheapest available stock and add each store's delivery fee once. The cheapest feasible subset wins. Because I try every subset, the result is optimal, and a test compares it to brute force on 60 random catalogues.

Third, **validation and approval**: a separate validator re-checks stock, deadline and budget. Approval stores a SHA-256 digest of the revision, inputs, price books and plan. If anything changes, the digest no longer matches and the approval is void.

Fourth, **checkout**: it requires an Idempotency-Key and runs in one transaction (BEGIN IMMEDIATE on SQLite, FOR UPDATE on Postgres), so retries and double clicks give one order, and any failure rolls everything back.

The frontend is a Next.js static export served by FastAPI, with live updates over Server-Sent Events and a polling fallback."

## 5-minute demo script

Use the timed table in [DEMO_GUIDE.md](DEMO_GUIDE.md#5-minute-version).

## 15 interview questions and answers

1. **Why not let the LLM pick the cart?** Prices and stock are exact data. An optimiser gives the provably best answer in milliseconds. A model could hallucinate a price or be prompt-injected. The model only does what code can't: turning language into structure.

2. **How do you know the optimiser is correct?** It is exhaustive over store subsets, and within a subset taking the cheapest unit first is optimal because every unit of a category is interchangeable and the fee is per store, not per unit. A test compares it to brute force on 60 seeded random catalogues.

3. **What happens with 20 stores?** 2^20 subsets is about a million: still feasible, but it grows exponentially. With pack sizes or minimum orders the greedy fill stops being optimal, and I would switch to an integer program (for example OR-Tools CP-SAT). The README states this limit.

4. **What is the digest for?** It binds approval to exactly what the user saw. If stock, price or constraints change after approval, the recomputed digest differs and checkout is refused. That prevents a stale or swapped cart from being bought.

5. **How is checkout idempotent?** The client sends an Idempotency-Key. The server stores the result under that key in the same transaction as the stock decrement. A retry returns the stored receipt instead of buying again. A test fires concurrent retries.

6. **Why SQLite, and what changed for concurrency?** It needs zero setup for a local demo. Originally every read took the write lock. I changed reads to plain SELECTs and enabled WAL, so readers no longer wait for writers. p95 read latency during writes fell from 110 ms to 7 ms in my benchmark.

7. **How do you handle provider failures?** Each failure is classified (timeout, 401, 429, invalid response). The provider goes on a cooldown (300 s for auth or quota errors, or `Retry-After`), and the request falls through to the next provider and finally to local rules. The UI labels which component answered.

8. **How did you evaluate the AI part?** Two layers. Offline, 17 scripted tests cover fences, prose, refusals, timeouts, extra fields and ADK review vetoes. Live, an opt-in script ran 7 real cases against OpenRouter Free: 4/7 then 5/7 after a prompt change, with timeouts and a refusal. I report both runs, including failures.

9. **What about prompt injection?** Injected text can at most change the five request fields, which the user sees and can edit before approving. Catalogue text is treated as data. The live injection case never changed the budget.

10. **What security controls exist?** Origin and Host checks (CSRF and DNS rebinding), an HTTP-only SameSite=Strict owner cookie, a CSP that blocks framing and external connections, `nosniff`, no secrets in the repo, and a packager that refuses to build if it finds a key-shaped string. There is no real authentication, and I say so.

11. **What was the hardest bug?** A regex for unsupported words contained `nuts?`, which matched inside "minutes", so "deliver in 30 minutes" was rejected. I fixed it with word boundaries and added 23 grammar cases that fail on the old code.

12. **How did you test the UI?** A Playwright script runs both main journeys at 1440 and 390 px and checks 7 widths for overflow, console errors, accessible names, Escape on the drawer, a visible focus ring and the offline error message.

13. **What did you measure for performance?** Session read latency under concurrent writes, request-to-cart time, cold start, JavaScript size and Web Vitals in a real browser, before and after, on the same machine. Removing unused packages cut initial JS from 217 to 181 KiB gzip, and reserving space for the summary card cut CLS from 0.12 to 0.02.

14. **Is it production ready?** No. It is a verified local demo. For production it needs authentication, a durable job queue instead of in-process tasks, migrations, and real merchant integrations. The Docker image and PostgreSQL path have not been run.

15. **What would you build next?** First, a live Gemini evaluation, so the intake model is chosen by measured accuracy. Then a durable queue with migrations so it can run on Cloud Run. Then an integer-programming solver once real constraints like pack sizes appear.
