# SWARM Live Price Comparison & Basket Optimization (Read-Only MCP)

## 1. Feature Boundary & Safety Contract

SWARM Live Price Comparison (`SWARM_LIVE_COMPARE`, **default OFF**) adds an isolated, read-only price comparison view (`Compare live prices`) alongside the existing sandbox `Order planner`.

- **Permitted Merchant Operations Only:** OAuth 2.1 sign-in, `initialize`, paginated `tools/list`, and explicitly reviewed read-only address/catalog queries.
- **Strictly Forbidden Operations:** `update_cart`, `add_to_cart`, `remove`, `reserve`, `checkout`, `create_order`, `pay`, `apply_coupon`, or any temporary cart writes to infer fees. Blocked unconditionally in `backend/mcp_providers.py` (`enforce_read_only_tool_policy`) even under malicious tool metadata.
- **Strict Sandbox Isolation:** Live comparisons use separate IDs (`cmp_*`), separate tables/collections (`live_connections`, `live_oauth_tx`, `live_comparisons`), and can never write to sandbox plans or enter `/api/plans/{id}/approve`, `/checkout`, or `/ucp/{merchant}`.
- **LLM Isolation:** Language models (`backend/live.py`, `backend/routing.py`) never receive provider tokens, MCP privileges, price-setting power, or basket selection authority.

---

## 2. Official Provider Verification Record (`2026-12-18`)

| Provider | Fixed Trusted Endpoint | OAuth 2.1 & Callback Status | Tool Discovery & Schema Status | Search & Pricing Status | Fee Coverage Status |
|---|---|---|---|---|---|
| **Swiggy Instamart** | `https://mcp.swiggy.com/im` | **LIVE VERIFIED locally (`2026-12-18`):** RFC 9728 (`resource: https://mcp.swiggy.com`), RFC 8414 (`/.well-known/oauth-authorization-server/auth`), RFC 7591 DCR accepted `http://localhost:8765/api/compare/oauth/instamart/callback` (`token_endpoint_auth_method: none`, PKCE `S256`, `scope: mcp:tools`), personal OTP login & SameSite=Strict completion succeeded. *Production HTTPS callback requires Swiggy Builders approval (`mcp.swiggy.com/builders/access/`).* | **LIVE VERIFIED (`17` tools discovered):** Read-only `get_addresses(page, pageSize)` & `search_products(addressId, query, offset)` (`readOnlyHint: true`, `destructiveHint: false`). Write/cart/payment tools (`update_cart`, `checkout`, `clear_cart`, `confirm_order`, etc.) unconditionally blocked. | **LIVE VERIFIED locally** on milk, bread, chips & Coca-Cola (`192` offers, prices in **rupees** via `price.offerPrice`, size-first multipacks like `"1 ltr x 12"`, `maxQuantity`, live `sla: 4 min`, `spinId`/`skuId`). | **Items only · fees unknown** (no non-mutating fee quote tool without cart mutation). |
| **Zepto** | `https://mcp.zepto.co.in/mcp` | **LIVE VERIFIED locally (`2026-12-18`):** RFC 9728 (`resource: https://mcp.zepto.co.in`), AS `https://auth.zepto.co.in`, RFC 7591 DCR accepted `http://localhost:8765/api/compare/oauth/zepto/callback` (`token_endpoint_auth_method: none`, PKCE `S256`), strictly read-only scopes granted (`tools:read dev.ucp.shopping.catalog.search:read dev.ucp.shopping.catalog.lookup:read dev.ucp.common.location.search:read dev.ucp.common.location.lookup:read`), personal OTP login & SameSite=Strict completion succeeded. *Production HTTPS callback requires GitHub allowlisting on `zeptonow/mcp`.* | **LIVE VERIFIED (`23` tools discovered via `scripts/discover_mcp.py`):** Read-only `list_saved_addresses()`, `get_location_serviceability(latitude, longitude)` (binds session store & returns live `ETA: 10 minutes`), `search_products(query, pageNumber)`, `search_multiple_products`, `get_product_details` (`readOnlyHint: true`, `destructiveHint: false`). All cart/order/payment tools excluded at both OAuth scope and transport guard. | **LIVE VERIFIED locally** on milk, bread, chips & Coca-Cola (`40` offers, prices & MRP confirmed in **integer paise**, `packSize`, live `availableQuantity`, `productVariantId`, live `10 min` ETA). | **Items only · fees unknown** (no non-mutating fee quote tool without cart mutation). |

---

## 3. Exact Derived Callback URLs

Derived dynamically from `SWARM_LIVE_CALLBACK_BASE` (falling back to the first `APP_ORIGIN` or current request origin):

| Environment | `SWARM_LIVE_CALLBACK_BASE` | Instamart Callback URL | Zepto Callback URL |
|---|---|---|---|
| **Local Dev** | `http://localhost:8765` | `http://localhost:8765/api/compare/oauth/instamart/callback` | `http://localhost:8765/api/compare/oauth/zepto/callback` *(request allowlisting on `zeptonow/mcp` if port/path differs from `http://localhost/callback`)* |
| **Cloud Run (Pre-approval ONLY — keep OFF until approved!)** | `https://swarm-763513914444.asia-south1.run.app` | `https://swarm-763513914444.asia-south1.run.app/api/compare/oauth/instamart/callback` *(requires Swiggy Builders production approval)* | `https://swarm-763513914444.asia-south1.run.app/api/compare/oauth/zepto/callback` *(requires `zeptonow/mcp` redirect allowlisting)* |

---

## 4. Provider Setup & Local Read-Only Verification Procedure

### Swiggy Instamart (Local Dev)
1. Ensure local redirect `http://localhost:8765/api/compare/oauth/instamart/callback` is set via `SWARM_LIVE_CALLBACK_BASE=http://localhost:8765`.
2. In `.env` (never committed):
   ```dotenv
   SWARM_LIVE_COMPARE=1
   SWARM_INSTAMART_ENABLED=1
   SWARM_LIVE_CALLBACK_BASE=http://localhost:8765
   ```
3. Start SWARM locally (`python start.py`), open `http://localhost:8765`, select **Compare live prices**, and click **Connect** on Swiggy Instamart to sign in via Swiggy's hosted OAuth flow.

### Zepto (Authorized Discovery + Mapping)
1. Confirm your callback URI is whitelisted on `github.com/zeptonow/mcp` (raise a GitHub issue for non-default paths/ports or production HTTPS domains).
2. Obtain an authorized read-only token via your local client and inspect tool schemas without calling any tool:
   ```powershell
   $env:SWARM_DISCOVERY_TOKEN = "<your_token>"
   .\.runtime\Scripts\python.exe scripts\discover_mcp.py --provider zepto --yes
   ```
3. Verify the read-only address tool, search tool, query/address parameter names, and whether prices are returned in `paise` or `rupees`, then set:
   ```dotenv
   SWARM_LIVE_COMPARE=1
   SWARM_ZEPTO_ENABLED=1
   SWARM_ZEPTO_ADDRESS_TOOL=<verified_readonly_address_tool>
   SWARM_ZEPTO_SEARCH_TOOL=<verified_readonly_search_tool>
   SWARM_ZEPTO_PRICE_UNIT=<paise|rupees>
   ```

---

## 5. Deployment Prerequisites & Owner-Binding Security Review

Do **not** enable `SWARM_LIVE_COMPARE=1` on a public/shared Cloud Run deployment until ALL prerequisites are satisfied:
1. **Provider Production Approval:** Written approval from Swiggy Builders (`mcp.swiggy.com/builders/access/`) and Zepto (`zeptonow/mcp` redirect allowlisting) confirming both redirect URIs AND permission for cross-platform price comparison display.
2. **Server-Managed Encryption Secret:** Mount a 32+ byte CSPRNG `SWARM_LIVE_TOKEN_SECRET` from Google Secret Manager. Deployed mode (`SWARM_DEPLOYED=1`) **fails closed** (`503`) if this secret is absent.
3. **Shared Multi-Worker Persistence:** Use Cloud Firestore (`SWARM_STORE=firestore`) or PostgreSQL — never local ephemeral SQLite — so OAuth transactions, encrypted tokens, and version checks stay consistent across workers and restarts.
4. **Strong Owner Binding:** In the current sandbox demo, owners are identified by an opaque `HttpOnly`, `Secure`, `SameSite=Strict` browser cookie (with cross-site callback trampoline + same-origin POST completion to prevent cookie overwriting, replay, and account-swapping). Before attaching real merchant accounts on a shared multi-user production site, upgrade owner identity to authenticated accounts (e.g. Firebase Authentication / Identity Platform).

---

## 6. Instant Reversible Rollback Procedure

1. **Immediate Feature Kill Switch (zero code change):**
   Set `SWARM_LIVE_COMPARE=0` (and/or `SWARM_INSTAMART_ENABLED=0`, `SWARM_ZEPTO_ENABLED=0`) in environment / Cloud Run config.
   - Hides the `Compare live prices` UI tab immediately.
   - Gates all `/api/compare/*` endpoints server-side (`404` / `403`).
   - Preserves `DELETE /api/compare/connections/{provider}` so previously connected users can still disconnect and revoke tokens cleanly.
   - Leaves sandbox `Order planner`, AI routing, checkout, and UCP export 100% unaffected.
2. **Code Rollback:** Revert to a prior Cloud Run revision (`./infra/rollback.sh <REVISION>`) or Git commit.
