"""Real UCP 2026-08-25 REST Platform Client with RFC 9421 signing, schema validation, and trace recording."""

from __future__ import annotations

import asyncio
import json
import ssl
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx

from backend.ucp_protocol import (
    CAP_FULFILLMENT,
    UCP_RELEASE_VERSION,
    NegotiationOutcome,
    ProfileCache,
    build_platform_profile,
    fetch_ucp_profile,
    negotiate_business_profile,
    resolve_rest_operations_from_openapi,
    validate_checkout_response_2026_08_25,
)
from backend.ucp_signing import (
    SigningIdentity,
    UcpSecurityError,
    origin_of,
    redact_trace_payload,
    sign_http_request,
    validate_ucp_url,
    verify_http_response_signature,
)

IST = timezone(timedelta(hours=5, minutes=30), "IST")


def _iso_now() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


def _safe_path(url: str) -> str:
    p = urlsplit(url)
    return p.path + (f"?{p.query}" if p.query else "")


_ID_TOKEN_CACHE: dict[str, tuple[str, float]] = {}
_ID_TOKEN_TTL_S = 2700.0  # 45 minutes (Google OIDC ID tokens live 60 minutes)


def _fetch_cloud_run_id_token_sync(audience: str) -> str:
    import google.auth.transport.requests
    import google.oauth2.id_token

    auth_req = google.auth.transport.requests.Request()
    return str(google.oauth2.id_token.fetch_id_token(auth_req, audience))


async def _fetch_cloud_run_id_token(audience: str) -> str:
    now = time.monotonic()
    cached = _ID_TOKEN_CACHE.get(audience)
    if cached and now < cached[1]:
        return cached[0]
    tok = await asyncio.to_thread(_fetch_cloud_run_id_token_sync, audience)
    _ID_TOKEN_CACHE[audience] = (tok, now + _ID_TOKEN_TTL_S)
    return tok


class UcpPlatformClient:
    """Executes real UCP HTTP(S) discovery, negotiation, and checkout REST operations."""

    def __init__(
        self,
        *,
        platform_origin: str = "http://127.0.0.1:8765",
        identity: SigningIdentity | None = None,
        platform_version: str = UCP_RELEASE_VERSION,
        ca_bundle: str | bool = True,
        allow_loopback_http: bool = True,
        timeout_s: float = 8.0,
        sign_requests: bool = True,
        use_cloud_run_iam_auth: bool = False,
        id_token_provider: Callable[[str], Awaitable[str]] | None = None,
    ):
        self.platform_origin = platform_origin.rstrip("/")
        self.identity = identity or SigningIdentity()
        self.platform_version = platform_version
        self.ca_bundle = ca_bundle
        self.allow_loopback_http = allow_loopback_http
        self.timeout_s = timeout_s
        self.sign_requests = sign_requests
        self.use_cloud_run_iam_auth = use_cloud_run_iam_auth
        self._id_token_provider = id_token_provider
        self.cache = ProfileCache()

    async def _auth_headers_for(
        self, url: str, allowed_origins: set[str] | None
    ) -> dict[str, str]:
        """Fetch a Google-signed Cloud Run ID token ONLY for explicitly allowlisted HTTPS origins."""
        if not self.use_cloud_run_iam_auth and self._id_token_provider is None:
            return {}
        target_origin = origin_of(url)
        if not target_origin.startswith("https://"):
            return {}
        if allowed_origins is not None:
            norm_allowed = {origin_of(o) for o in allowed_origins if o}
            if target_origin not in norm_allowed:
                raise UcpSecurityError(
                    "untrusted_origin",
                    400,
                    f"Refusing to attach Cloud Run identity token to untrusted origin '{target_origin}'",
                )
        provider = self._id_token_provider or _fetch_cloud_run_id_token
        tok = await provider(target_origin)
        return {"X-Serverless-Authorization": f"Bearer {tok}"}

    def platform_profile_url(self) -> str:
        return f"{self.platform_origin}/.well-known/ucp"

    def platform_profile(self) -> dict[str, Any]:
        return build_platform_profile(
            self.platform_origin,
            self.identity,
            version=self.platform_version,
        )

    def _trace(
        self,
        *,
        merchant_key: str,
        merchant_name: str,
        operation: str,
        method: str,
        url: str,
        status_code: int | None,
        duration_ms: float,
        request_id: str,
        plan_rev: int,
        request_body: Any = None,
        response_body: Any = None,
        validation_messages: list[str] | None = None,
        signature_status: str = "",
        error: str = "",
    ) -> dict[str, Any]:
        return redact_trace_payload(
            {
                "ts": time.time(),
                "timestamp": _iso_now(),
                "plan_rev": plan_rev,
                "merchant_key": merchant_key,
                "merchant_name": merchant_name,
                "operation": operation,
                "method": method,
                "origin": origin_of(url)
                if url.startswith(("http://", "https://"))
                else "",
                "path": _safe_path(url),
                "status_code": status_code,
                "duration_ms": round(duration_ms, 1),
                "correlation_id": request_id,
                "signature_status": signature_status,
                "validation_messages": list(validation_messages or []),
                "error": error,
                "request_json": request_body,
                "response_json": response_body,
            }
        )

    async def discover_merchant(
        self,
        *,
        merchant_key: str,
        merchant_name: str,
        origin: str,
        allowed_origins: set[str] | None,
        plan_rev: int = 0,
        force_refresh: bool = False,
        strict_release_validation: bool = True,
    ) -> tuple[NegotiationOutcome, dict[str, Any]]:
        req_id = str(uuid.uuid4())
        disc_url = origin.rstrip("/") + "/.well-known/ucp"
        plat_prof = self.platform_profile()
        t0 = time.perf_counter()
        try:
            auth_hdrs = await self._auth_headers_for(disc_url, allowed_origins)
            (
                doc,
                cached,
                fetched_at,
                expires_at,
                status_code,
                dur_ms,
            ) = await fetch_ucp_profile(
                disc_url,
                allowed_origins=allowed_origins,
                cache=self.cache,
                ca_bundle=self.ca_bundle,
                allow_loopback_http=self.allow_loopback_http,
                timeout_s=self.timeout_s,
                headers={
                    "UCP-Agent": f'profile="{self.platform_profile_url()}"',
                    "Request-Id": req_id,
                    **auth_hdrs,
                },
                force_refresh=force_refresh,
            )
            outcome = negotiate_business_profile(
                merchant_key=merchant_key,
                merchant_name=merchant_name,
                origin=origin.rstrip("/"),
                business_profile=doc,
                platform_profile=plat_prof,
                allowed_origins=allowed_origins,
                allow_loopback_http=self.allow_loopback_http,
                strict_release_validation=strict_release_validation,
            )
            outcome.cached = cached
            outcome.fetched_at = fetched_at
            outcome.expires_at = expires_at
            val_msgs = list(outcome.validation_errors) + [
                f"[{e.category}] {e.reason}" for e in outcome.exclusions
            ]
            if outcome.compatible and not val_msgs:
                val_msgs = [
                    f"Validated UCP {outcome.negotiated_version} profile and REST binding"
                ]
            trace = self._trace(
                merchant_key=merchant_key,
                merchant_name=merchant_name,
                operation="discover",
                method="GET",
                url=disc_url,
                status_code=status_code,
                duration_ms=dur_ms,
                request_id=req_id,
                plan_rev=plan_rev,
                response_body=doc,
                validation_messages=val_msgs,
            )
            return outcome, trace
        except UcpSecurityError as exc:
            dur_ms = (time.perf_counter() - t0) * 1000
            status_tag = (
                "untrusted"
                if exc.code
                in (
                    "untrusted_origin",
                    "ssrf_blocked",
                    "unexpected_redirect",
                    "insecure_url",
                )
                else "malformed"
                if exc.code == "malformed_json"
                else "offline"
            )
            outcome = NegotiationOutcome(
                compatible=False,
                merchant_key=merchant_key,
                merchant_name=merchant_name,
                origin=origin.rstrip("/"),
                status=status_tag,
                platform_version=self.platform_version,
                validation_errors=[exc.message],
                plain_summary=f"{merchant_name} could not be verified ({exc.message}) and was excluded.",
            )
            trace = self._trace(
                merchant_key=merchant_key,
                merchant_name=merchant_name,
                operation="discover",
                method="GET",
                url=disc_url,
                status_code=exc.status_code,
                duration_ms=dur_ms,
                request_id=req_id,
                plan_rev=plan_rev,
                validation_messages=[exc.message],
                error=exc.message,
            )
            return outcome, trace
        except (httpx.HTTPError, OSError) as exc:
            dur_ms = (time.perf_counter() - t0) * 1000
            msg = f"Unreachable ({type(exc).__name__}): {exc}"
            outcome = NegotiationOutcome(
                compatible=False,
                merchant_key=merchant_key,
                merchant_name=merchant_name,
                origin=origin.rstrip("/"),
                status="offline",
                platform_version=self.platform_version,
                validation_errors=[msg],
                plain_summary=f"{merchant_name} is offline or unreachable and was excluded.",
            )
            trace = self._trace(
                merchant_key=merchant_key,
                merchant_name=merchant_name,
                operation="discover",
                method="GET",
                url=disc_url,
                status_code=None,
                duration_ms=dur_ms,
                request_id=req_id,
                plan_rev=plan_rev,
                validation_messages=[msg],
                error=msg,
            )
            return outcome, trace

    def _verify_opt(self) -> ssl.SSLContext | bool:
        return (
            ssl.create_default_context(cafile=self.ca_bundle)
            if isinstance(self.ca_bundle, str)
            else self.ca_bundle
        )

    async def fetch_sandbox_catalog(
        self,
        *,
        origin: str,
        allowed_origins: set[str] | None,
        session_scope: str | None = None,
    ) -> dict[str, Any] | None:
        """Explicitly fetch sandbox merchant catalog (kept separate from /.well-known/ucp)."""
        url = origin.rstrip("/") + "/catalog"
        validate_ucp_url(
            url,
            allowed_origins=allowed_origins,
            allow_loopback_http=self.allow_loopback_http,
        )
        headers: dict[str, str] = {"Accept": "application/json"}
        if session_scope:
            headers["X-SWARM-Session-Scope"] = session_scope
        try:
            headers.update(await self._auth_headers_for(url, allowed_origins))
            async with httpx.AsyncClient(
                verify=self._verify_opt(),
                follow_redirects=False,
                timeout=self.timeout_s,
            ) as client:
                r = await client.get(url, headers=headers)
            if r.status_code == 200:
                return r.json()
        except (httpx.HTTPError, ValueError, UcpSecurityError):
            return None
        return None

    async def fetch_merchant_html(
        self,
        url: str,
        *,
        allowed_origins: set[str],
        session_scope: str | None = None,
    ) -> tuple[int, str]:
        """Fetch an HTML receipt or continuation page from an authorized private merchant."""
        validate_ucp_url(
            url,
            allowed_origins=allowed_origins,
            allow_loopback_http=self.allow_loopback_http,
        )
        headers: dict[str, str] = {"Accept": "text/html"}
        if session_scope:
            headers["X-SWARM-Session-Scope"] = session_scope
        headers.update(await self._auth_headers_for(url, allowed_origins))
        async with httpx.AsyncClient(
            verify=self._verify_opt(),
            follow_redirects=False,
            timeout=self.timeout_s,
        ) as client:
            resp = await client.get(url, headers=headers)
        return resp.status_code, resp.text

    async def _call_checkout_op(
        self,
        *,
        outcome: NegotiationOutcome,
        operation_id: str,
        checkout_id: str | None = None,
        payload: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        allowed_origins: set[str] | None = None,
        plan_rev: int = 0,
        validate_schema: bool = True,
        session_scope: str | None = None,
    ) -> tuple[int | None, dict[str, Any] | None, dict[str, Any]]:
        assert outcome.service_endpoint
        ops = resolve_rest_operations_from_openapi(outcome.service_endpoint)
        method, url_tpl = ops[operation_id]
        url = url_tpl.replace("{id}", checkout_id or "")
        validate_ucp_url(
            url,
            allowed_origins=allowed_origins,
            allow_loopback_http=self.allow_loopback_http,
        )
        req_id = str(uuid.uuid4())
        headers: dict[str, str] = {
            "Accept": "application/json",
            "UCP-Agent": f'profile="{self.platform_profile_url()}"',
            "Request-Id": req_id,
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if session_scope:
            headers["X-SWARM-Session-Scope"] = session_scope
        raw_body = b""
        if payload is not None:
            raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"

        if self.sign_requests:
            headers.update(
                sign_http_request(
                    self.identity,
                    method=method,
                    url=url,
                    headers=headers,
                    body=raw_body,
                )
            )
        # Attach Cloud Run IAM token AFTER RFC 9421 signing so platform stripping does not break signatures.
        try:
            headers.update(await self._auth_headers_for(url, allowed_origins))
        except Exception as exc:  # noqa: BLE001
            err = f"Cloud Run identity auth error: {type(exc).__name__}"
            trace = self._trace(
                merchant_key=outcome.merchant_key,
                merchant_name=outcome.merchant_name,
                operation=operation_id,
                method=method,
                url=url,
                status_code=None,
                duration_ms=0.0,
                request_id=req_id,
                plan_rev=plan_rev,
                request_body=payload,
                validation_messages=[err],
                error=err,
            )
            return None, None, trace

        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                verify=self._verify_opt(),
                follow_redirects=False,
                timeout=self.timeout_s,
            ) as client:
                resp = await client.request(
                    method, url, content=raw_body or None, headers=headers
                )
            dur_ms = (time.perf_counter() - t0) * 1000
        except (httpx.HTTPError, OSError) as exc:
            dur_ms = (time.perf_counter() - t0) * 1000
            err = f"Transport error ({type(exc).__name__}): {exc}"
            trace = self._trace(
                merchant_key=outcome.merchant_key,
                merchant_name=outcome.merchant_name,
                operation=operation_id,
                method=method,
                url=url,
                status_code=None,
                duration_ms=dur_ms,
                request_id=req_id,
                plan_rev=plan_rev,
                request_body=payload,
                validation_messages=[err],
                error=err,
            )
            return None, None, trace

        sig_status = "Unsigned response"
        jwks = (
            list(
                (outcome.profile or {}).get("keys")
                or (outcome.profile or {}).get("signing_keys")
                or []
            )
            if outcome.profile
            else []
        )
        if resp.headers.get("signature"):
            _, sig_status = verify_http_response_signature(
                status_code=resp.status_code,
                headers=dict(resp.headers),
                body=resp.content,
                jwks=jwks,
            )

        try:
            resp_json = resp.json()
        except ValueError:
            resp_json = None

        val_msgs: list[str] = []
        if (
            validate_schema
            and isinstance(resp_json, dict)
            and 200 <= resp.status_code < 300
            and outcome.negotiated_version == UCP_RELEASE_VERSION
            and "id" in resp_json
        ):
            val_msgs = validate_checkout_response_2026_08_25(
                resp_json,
                with_fulfillment=CAP_FULFILLMENT in outcome.agreed_extensions,
            )
            if not val_msgs:
                val_msgs = [f"Passed pinned UCP {UCP_RELEASE_VERSION} checkout schema"]

        err_msg = ""
        if resp.status_code >= 400:
            err_msg = f"HTTP {resp.status_code}"
            if isinstance(resp_json, dict) and resp_json.get("messages"):
                first = resp_json["messages"][0]
                if isinstance(first, dict) and first.get("content"):
                    err_msg = f"HTTP {resp.status_code}: {first.get('code', '')} — {first['content']}"

        trace = self._trace(
            merchant_key=outcome.merchant_key,
            merchant_name=outcome.merchant_name,
            operation=operation_id,
            method=method,
            url=url,
            status_code=resp.status_code,
            duration_ms=dur_ms,
            request_id=req_id,
            plan_rev=plan_rev,
            request_body=payload,
            response_body=resp_json,
            validation_messages=val_msgs,
            signature_status=sig_status,
            error=err_msg,
        )
        return resp.status_code, resp_json, trace

    async def create_checkout(
        self,
        *,
        outcome: NegotiationOutcome,
        payload: dict[str, Any],
        idempotency_key: str,
        allowed_origins: set[str] | None = None,
        plan_rev: int = 0,
        validate_schema: bool = True,
        session_scope: str | None = None,
    ) -> tuple[int | None, dict[str, Any] | None, dict[str, Any]]:
        return await self._call_checkout_op(
            outcome=outcome,
            operation_id="create_checkout",
            payload=payload,
            idempotency_key=idempotency_key,
            allowed_origins=allowed_origins,
            plan_rev=plan_rev,
            validate_schema=validate_schema,
            session_scope=session_scope,
        )

    async def get_checkout(
        self,
        *,
        outcome: NegotiationOutcome,
        checkout_id: str,
        allowed_origins: set[str] | None = None,
        plan_rev: int = 0,
        validate_schema: bool = True,
        session_scope: str | None = None,
    ) -> tuple[int | None, dict[str, Any] | None, dict[str, Any]]:
        return await self._call_checkout_op(
            outcome=outcome,
            operation_id="get_checkout",
            checkout_id=checkout_id,
            allowed_origins=allowed_origins,
            plan_rev=plan_rev,
            validate_schema=validate_schema,
            session_scope=session_scope,
        )

    async def update_checkout(
        self,
        *,
        outcome: NegotiationOutcome,
        checkout_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
        allowed_origins: set[str] | None = None,
        plan_rev: int = 0,
        validate_schema: bool = True,
        session_scope: str | None = None,
    ) -> tuple[int | None, dict[str, Any] | None, dict[str, Any]]:
        return await self._call_checkout_op(
            outcome=outcome,
            operation_id="update_checkout",
            checkout_id=checkout_id,
            payload=payload,
            idempotency_key=idempotency_key,
            allowed_origins=allowed_origins,
            plan_rev=plan_rev,
            validate_schema=validate_schema,
            session_scope=session_scope,
        )

    async def complete_checkout(
        self,
        *,
        outcome: NegotiationOutcome,
        checkout_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
        allowed_origins: set[str] | None = None,
        plan_rev: int = 0,
        validate_schema: bool = True,
        session_scope: str | None = None,
    ) -> tuple[int | None, dict[str, Any] | None, dict[str, Any]]:
        return await self._call_checkout_op(
            outcome=outcome,
            operation_id="complete_checkout",
            checkout_id=checkout_id,
            payload=payload,
            idempotency_key=idempotency_key,
            allowed_origins=allowed_origins,
            plan_rev=plan_rev,
            validate_schema=validate_schema,
            session_scope=session_scope,
        )

    async def cancel_checkout(
        self,
        *,
        outcome: NegotiationOutcome,
        checkout_id: str,
        idempotency_key: str,
        allowed_origins: set[str] | None = None,
        plan_rev: int = 0,
        validate_schema: bool = True,
        session_scope: str | None = None,
    ) -> tuple[int | None, dict[str, Any] | None, dict[str, Any]]:
        return await self._call_checkout_op(
            outcome=outcome,
            operation_id="cancel_checkout",
            checkout_id=checkout_id,
            idempotency_key=idempotency_key,
            allowed_origins=allowed_origins,
            plan_rev=plan_rev,
            validate_schema=validate_schema,
            session_scope=session_scope,
        )
