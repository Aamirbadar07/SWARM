# Security

SWARM is a local sandbox. It has no real payments, no real merchants and no user accounts.

## Reporting

Report suspected vulnerabilities privately to the repository owner (Md Aamir Badar) through the hosting platform's private vulnerability reporting, not in a public issue. Include steps to reproduce. Never include real credentials.

## Design controls

| Risk | Control | Verified by |
|---|---|---|
| Cross-site requests and DNS rebinding | `Origin` must equal the app origin. In local mode the Host must be localhost | curl checks (403), middleware |
| Session access across browsers | Random HTTP-only `SameSite=Strict` owner cookie; every query filters on owner; unknown or foreign ids return 404 | `test_isolation` |
| XSS, clickjacking, MIME sniffing | React escaping, CSP (`default-src 'self'`, `connect-src 'self'`, `frame-ancestors 'none'`, `object-src 'none'`), `nosniff`, `X-Frame-Options: DENY`, `no-referrer` | `test_security_headers_and_health`, e2e with no CSP violations |
| Model or prompt injection changing money | Models only fill a five-field schema; extra fields are dropped; prices, stock, approval and checkout are deterministic and revalidated | `test_extra_fields_cannot_authorize_anything`, `test_untrusted_catalog_text`, live injection case |
| Approving a different cart than shown | SHA-256 digest over revision, inputs, books and plan; recomputed at checkout | `test_replan`, `test_invalidation` |
| Duplicate or partial orders | Idempotency key, single transaction, rollback on any failure | `test_retry`, `test_atomic`, e2e double-click |
| Secret leakage | Keys only from the environment or the in-memory launcher; `.env*` ignored; provider errors reduced to fixed labels; packager aborts on key-shaped strings | `test_safe_provider_status`, packager negative test |
| Unintended external calls or cost | Every provider is off by default and needs an explicit flag; OpenRouter is limited to `openrouter/free` with zero price ceilings and data collection denied | `test_no_consent`, `test_disabled_provider_makes_no_call` |
| Vulnerable dependencies | Pinned lock files; `pip-audit` and `npm audit` in CI | 0 known vulnerabilities on 18 Dec 2026 |
| Demo controls in a deployment | Disabled when `SWARM_DEPLOYED=1` | code path in `control()` |

## Known limits

- There is no real authentication. Anyone who can reach the server can create sessions. Keep it on localhost, or put an identity-aware proxy in front before hosting.
- `script-src` allows `'unsafe-inline'` because the static Next.js export bootstraps with inline scripts. Hash- or nonce-based CSP would need build-time support.
- There is no rate limiting on session creation. That is fine on localhost, not on the internet.
- Gemini and NVIDIA usage is not capped by SWARM. Their billing depends on your account.
