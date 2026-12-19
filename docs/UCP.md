# SWARM — Universal Commerce Protocol (UCP 2026-08-25) Integration & Verification

## 1. Versioned Architecture & Legacy Preservation

SWARM maintains two strictly separated UCP surfaces so existing consumers and tests remain 100% backward-compatible:

| Surface | Target Release | Feature Gate | Role & Behavior |
|---|---|---|---|
| **Legacy Read-Only Export** (`GET /api/plans/{id}/ucp/{merchant}`, `backend/protocol.py`, `shared/ucp/`) | `2026-01-23` | Always on (existing contract) | Custom read-only cart snapshot export of a computed SWARM plan validated locally against `shared/ucp/*.json`. Preserved verbatim; never relabeled as a standard UCP checkout session. |
| **UCP Shopping Checkout REST Platform & Sandbox Merchants** (`backend/ucp_*.py`, `merchants/ucp_server.py`, `shared/ucp_2026_08_25/`, `frontend/app/UcpInspector.tsx`) | **`2026-08-25`** (`ucp-sdk==20260825.0.0`) | `SWARM_UCP_ENABLED=0`, `SWARM_UCP_INSPECTOR=0` (**default OFF**) | Real multi-origin UCP `2026-08-25` discovery (`/.well-known/ucp`), capability/version negotiation with dependency pruning, RFC 9421 `ES256` + RFC 9530 `Content-Digest` HTTP signing, full 5-operation REST checkout lifecycle (`Create`, `Retrieve`, `Update`, `Complete`, `Cancel`) linked to the SWARM optimizer, explicit human approval binding, simulated test payment handler (`mock_payment_handler`), and interactive read-only protocol inspector. |

### Pinned Official Source-of-Truth Artifacts
- **Target Specification Release:** `v2026-08-25` (ratified stable release `2026-08-25`)
- **Official Python SDK:** `ucp-sdk==20260825.0.0` (pinned in `requirements.lock`; `pip-audit` = 0 vulnerabilities)
- **Pinned Offline Schemas & OpenAPI:** 87 transitive official artifacts from `https://ucp.dev/2026-08-25/` (including `services/shopping/rest.openapi.json`, `schemas/profile.json`, `schemas/ucp.json`, `schemas/shopping/checkout.json`, `schemas/shopping/fulfillment.json`, `schemas/common/types/*`) stored in `shared/ucp_2026_08_25/` with exact SHA-256 checksums recorded in `shared/ucp_2026_08_25/MANIFEST.json`.
- **Strict Live-MCP Isolation:** `SWARM_UCP_ENABLED` and `SWARM_UCP_INSPECTOR` are completely independent from `SWARM_MODE`, `SWARM_LIVE_COMPARE`, `SWARM_INSTAMART_ENABLED`, and `SWARM_ZEPTO_ENABLED`. Live comparison IDs (`cmp_*`) are unconditionally rejected (`HTTP 400`) at every `/api/ucp/*` boundary; Zepto/Instamart credentials or catalog data are never forwarded to sandbox merchants.

---

## 2. Sequence Diagram — One User Brief Through Separate UCP Merchant Checkouts

```mermaid
sequenceDiagram
    actor User
    participant SWARM as SWARM Platform (8765)<br/>/.well-known/ucp
    participant GK as Garden Kitchen (8801)<br/>UCP 2026-08-25 Business
    participant CM as Citrus Market (8802)<br/>UCP 2026-08-25 Business
    participant CC as Cocoa Corner (8803)<br/>UCP 2026-08-25 Business

    User->>SWARM: Brief: 50 guests, veg snacks/drinks/desserts, ₹5,000, before 4 PM
    User->>SWARM: Discover & negotiate UCP
    par Real HTTP(S) Discovery & Negotiation
        SWARM->>GK: GET /.well-known/ucp (UCP-Agent)
        GK-->>SWARM: 200 Profile (2026-08-25, checkout+fulfillment, keys[])
        SWARM->>CM: GET /.well-known/ucp (UCP-Agent)
        CM-->>SWARM: 200 Profile (2026-08-25, checkout+fulfillment, keys[])
        SWARM->>CC: GET /.well-known/ucp (UCP-Agent)
        CC-->>SWARM: 200 Profile (2026-08-25, checkout+fulfillment, keys[])
    end
    Note over SWARM: Deterministic Optimizer -> ₹3,900 split (A + B + C, saves ₹800)

    User->>SWARM: Prepare UCP checkouts (Rev 2)
    SWARM->>GK: POST /ucp/v1/checkout-sessions (Signed ES256, Idempotency-Key)
    GK-->>SWARM: 201 chk_a_... (ready_for_complete, ₹1,300)
    SWARM->>CM: POST /ucp/v1/checkout-sessions (Signed ES256, Idempotency-Key)
    CM-->>SWARM: 201 chk_b_... (ready_for_complete, ₹1,000)
    SWARM->>CC: POST /ucp/v1/checkout-sessions (Signed ES256, Idempotency-Key)
    CC-->>SWARM: 201 chk_c_... (ready_for_complete, ₹1,600)

    User->>SWARM: Change deadline -> "Before 3 PM" (Rev 3)
    Note over SWARM: Cocoa Corner ETA 3:15 PM misses 3:00 PM -> Replan ₹4,050 (A + B); prior approval invalidated
    User->>SWARM: Update UCP checkouts (Rev 3)
    SWARM->>CC: POST /ucp/v1/checkout-sessions/chk_c_.../cancel
    CC-->>SWARM: 200 canceled (superseded)
    SWARM->>GK: PUT /ucp/v1/checkout-sessions/chk_a_... (full replacement)
    GK-->>SWARM: 200 ready_for_complete (₹1,300)
    SWARM->>CM: PUT /ucp/v1/checkout-sessions/chk_b_... (brownies added)
    CM-->>SWARM: 200 ready_for_complete (₹2,750)
    Note over SWARM: Authoritative reconciled total = ₹4,050 (single delivery fee per merchant)

    User->>SWARM: Explicit Approve UCP checkouts (bound to owner, Rev 3, digest, expiry)
    User->>SWARM: Complete UCP checkouts (mock_payment_handler, success_token)
    SWARM->>GK: POST /ucp/v1/checkout-sessions/chk_a_.../complete (durable Idempotency-Key)
    GK-->>SWARM: 200 completed (ORD-A-... receipt, stock decremented once)
    SWARM->>CM: POST /ucp/v1/checkout-sessions/chk_b_.../complete (durable Idempotency-Key)
    CM-->>SWARM: 200 completed (ORD-B-... receipt, stock decremented once)
    SWARM-->>User: Display 2 simulated receipts + redacted Inspector traces
```

---

## 3. Setup, Local One-Command Demo Launcher & Instant Rollback

### One-Command Local Demo (Windows)
```powershell
# Starts Garden Kitchen (8801), Citrus Market (8802), Cocoa Corner (8803), and SWARM (8765)
.\START-SWARM-UCP.cmd

# Optional: run merchants over local test CA HTTPS (verifies real TLS without disabling cert validation)
.\START-SWARM-UCP.cmd --tls
```
Or cross-platform via Python:
```bash
python scripts/run_ucp_demo.py
```

### Reproducible Verification Commands
1. **Offline & local multi-server UCP tests (part of normal CI):**
   ```powershell
   .\.runtime\Scripts\python.exe -m unittest tests\test_ucp_checkout.py -v
   ```
2. **Browser E2E & screenshot verification (UCP + Inspector + Live Compare coexisting):**
   ```powershell
   .\.runtime\Scripts\python.exe scripts\verify_ucp_ui.py
   ```
3. **Opt-in Official Conformance Suite (`Universal-Commerce-Protocol/conformance` @ `5d9e2140a199d9cb4b56bb78479ef18bcc5b0394`):**
   ```powershell
   # Terminal 1: start a local SWARM business server
   .\.runtime\Scripts\python.exe -m merchants.ucp_server --merchant A --port 8891 --db $env:TEMP\ucp_conf.db

   # Terminal 2 (inside unmodified conformance checkout using its own venv):
   # Set SWARM_ROOT in terminal 2 to the absolute path of your SWARM clone.
   python runner.py --server_url=http://127.0.0.1:8891 --simulation_secret=swarm-ucp-sandbox-sim `
     --conformance_input=$env:SWARM_ROOT\tests\ucp_conformance\conformance_input.json `
     --fixture_config=$env:SWARM_ROOT\tests\ucp_conformance\test_fixtures.json --suite=all
   ```
4. **Opt-in Independent Interoperability (`Universal-Commerce-Protocol/samples` @ `63b930a220d00c5837e237be2e88849371462fe0` + `ucp-sdk==20260825.0.0`):**
   ```powershell
   .\.runtime\Scripts\python.exe scripts\run_ucp_interop.py `
     --samples-dir <path-to-samples-checkout> `
     --upstream-python <path-to-upstream-venv-python>
   ```

### Instant Reversible Rollback
1. **Zero-code feature kill switch:** Set `SWARM_UCP_ENABLED=0` and `SWARM_UCP_INSPECTOR=0` (the default in `.env.example`, `.github/workflows/ci.yml`, and the local defaults).
   - Immediately hides the UCP sandbox card and `"Inspect UCP"` button in the UI.
   - Returns `HTTP 404` for `GET /.well-known/ucp` and all `/api/ucp/sessions/*` routes.
   - Preserves the legacy `2026-01-23` `GET /api/plans/{id}/ucp/{merchant}` export, sandbox checkout, and Live Price Comparison completely untouched.
2. **Process cleanup:** Press `Ctrl+C` in the `START-SWARM-UCP.cmd` console (terminates all 4 servers cleanly) or run `STOP-SWARM.cmd`.

---

## 4. Scope Matrix (Implemented vs Out-of-Scope Capabilities)

| Area | Status in SWARM Today | Notes / Prerequisites |
|---|---|---|
| `dev.ucp.shopping` REST binding (`2026-08-25`) | **Implemented & verified** | 5 checkout operations resolved from pinned `rest.openapi.json` over real HTTP/HTTPS. |
| `dev.ucp.shopping.checkout` (`2026-08-25`) | **Implemented & conformance-verified** | Full lifecycle, authoritative INR paise totals, `requires_escalation` + HTML `continue_url`, durable idempotency + `409` conflict, `422 version_unsupported`, zero credential echo. |
| `dev.ucp.shopping.fulfillment` (`2026-08-25`) | **Implemented & conformance-verified** | Hierarchical `methods -> destinations -> groups -> options` with `Description` objects (`plain`), consolidated single group per method (FUL-008), RFC 3339 delivery windows. |
| RFC 9421 `ES256` + RFC 9530 `Content-Digest` | **Implemented & tested** | Signed platform requests and signed business responses using JWK `keys[]` with RFC 7638 `kid` thumbprints. |
| `dev.mock.payment_handler` (`mock_payment_handler`) | **Sandbox test-only** | Accepts test tokens (`success_token`, `fail_token`, `escalate_token`) and synthetic test cards (`4242...`) without storing or echoing credentials. **No real money.** |
| `dev.ucp.shopping.cart`, `catalog.search`, `catalog.lookup`, `discount`, `buyer_consent`, `order` webhooks, `dev.ucp.common.identity_linking` | **Out of scope (not advertised)** | Intentionally omitted from discovery profiles; skipped cleanly by official conformance suite (`capability not advertised`). |
| MCP / A2A / Embedded UCP transport bindings | **Out of scope** | REST binding only for UCP checkout (SWARM's separate read-only MCP integration targets Swiggy Instamart & Zepto independently). |
| Real PSP / Google Pay / Shop Pay production handlers | **Out of scope** | Requires merchant PSP credentials, PCI compliance, and handler-specific enrollment. |
| Google Merchant Center / Google Search / Gemini surface placement | **Out of scope (external Google onboarding)** | Requires production HTTPS domain, Google Merchant Center account, official `platforms/google.yaml` certification profile (including `order` webhooks, `discount`, Google Pay), and Google approval. |

---

## 5. 60-Second Judge Demo Walkthrough

1. Launch `.\START-SWARM-UCP.cmd` and open `http://127.0.0.1:8765`.
2. Click **Try sample order** → SWARM plans 50 vegetarian guests under ₹5,000 before 4 PM (**₹3,900** across Garden Kitchen, Citrus Market, Cocoa Corner; saves **₹800**).
3. In the **UCP multi-merchant checkout** panel, click **Discover & negotiate UCP** → SWARM fetches live `/.well-known/ucp` profiles from ports `8801`–`8803` and confirms `UCP 2026-08-25` compatibility.
4. Click **Prepare UCP checkouts** → SWARM creates 3 independent UCP checkout sessions (`₹1,300 + ₹1,000 + ₹1,600 = ₹3,900`).
5. Click quick edit **Before 3 PM** → SWARM replans to **₹4,050** across Garden Kitchen + Citrus Market (delivery moves from `3:15 PM → 2:45 PM IST`, Cocoa Corner dropped).
6. Click **Update UCP checkouts (Rev 3)** → SWARM sends real `POST /cancel` to Cocoa Corner (`superseded / canceled`) and `PUT` full-replacement updates to Garden Kitchen and Citrus Market (`₹4,050` reconciled).
7. Click **Approve UCP checkouts (₹4,050)** → then **Complete UCP checkouts** → SWARM completes both independent merchant sessions and displays two simulated order receipts (`ORD-A-...`, `ORD-B-...`).
8. Click **Inspect UCP** to open the frosted-glass side drawer and step through **Discovery**, **Negotiation**, **Checkout**, **Messages** (compare Rev 2 vs Rev 3 + download server-redacted JSON), **Payments** and **Verification** (recorded protocol evidence).

---

## 6. What SWARM Can (and Cannot) Claim Today

- **CAN claim today:**
  - Real local multi-origin UCP `2026-08-25` REST discovery, capability/version negotiation with dependency pruning, RFC 9421 `ES256` request/response signing, and full 5-operation checkout lifecycle (`Create`, `Retrieve`, `Update`, `Complete`, `Cancel`) linked to SWARM's deterministic multi-merchant optimizer.
  - Passing verification against the unmodified official `Universal-Commerce-Protocol/conformance` suite (`5d9e2140a199`) across all advertised `2026-08-25` shopping checkout & fulfillment capabilities (recorded in `docs/ucp_verification_evidence.json`).
  - Independent cross-implementation HTTP interoperability with the upstream `Universal-Commerce-Protocol/samples` Flower Shop server (`63b930a220d0`, proving `2026-08-25` vs `2026-04-08` version mismatch detection AND complete create/get/update/complete/cancel lifecycle on its published `2026-04-08` release) plus standalone `ucp-sdk==20260825.0.0` client verification against SWARM.
  - Read-only local-only MCP live price comparison on personal Swiggy Instamart & Zepto accounts (kept strictly isolated from UCP sandbox checkouts and disabled on public deployments).
- **CANNOT claim today:**
  - Full UCP platform certification (`platforms/google.yaml`), Google Merchant Center approval, or placement in Google Search / Gemini.
  - Real payments, real money movement, or production PSP / Google Pay / Shop Pay processing (the optional operator flow uses Razorpay Test Mode).
  - Native UCP checkout support on Swiggy Instamart or Zepto (their public MCP endpoints are used strictly read-only for local price comparison).
