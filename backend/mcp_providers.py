"""Official Streamable HTTP MCP transport, OAuth 2.1 PKCE S256 helper,
and strict read-only Swiggy Instamart & Zepto adapters.

Protocol & docs verification date: 2026-12-18.
- Swiggy Instamart MCP: https://mcp.swiggy.com/im
  Verified read-only tools from Swiggy Builders docs: `get_addresses`, `search_products`.
  Write tools such as `update_cart`, `checkout` are strictly blocked at the transport layer.
- Zepto MCP: https://mcp.zepto.co.in/mcp
  Verified OAuth endpoint & redirect URI whitelist from github.com/zeptonow/mcp.
  Exact read-only tool schemas require authorized `tools/list` discovery and explicit mapping.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from urllib.parse import urlencode, urlparse

import httpx2
from mcp import types as mcp_types
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from backend.live_basket import (
    MaskedDestination,
    NormalizedOffer,
    ProviderFeePolicy,
    ProviderId,
    iso_ist,
    normalize_unit_amount,
    now_ist,
    parse_pack_spec_from_text,
    sanitize_untrusted_text,
)

logger = logging.getLogger("swarm.mcp")

DOCS_VERIFIED_DATE = "2026-12-18"

# Fixed, trusted official provider MCP endpoints (never user-supplied).
TRUSTED_PROVIDER_ENDPOINTS: dict[ProviderId, str] = {
    "instamart": "https://mcp.swiggy.com/im",
    "zepto": "https://mcp.zepto.co.in/mcp",
}

# Verified Zepto whitelisted redirect prefixes from github.com/zeptonow/mcp (2026-12-18).
ZEPTO_WHITELISTED_REDIRECTS: tuple[str, ...] = (
    "http://localhost",
    "http://localhost/callback",
    "http://127.0.0.1",
    "http://127.0.0.1/callback",
    "https://oauth.pstmn.io/v1/callback",
    "https://vscode.dev/redirect",
    "https://insiders.vscode.dev/redirect",
    "https://claude.ai/api/mcp/auth_callback",
    "claude://claude.ai/settings/connectors",
)

# Hard transport-level blocklist: ANY write, cart, reservation, payment, or order tool is unconditionally forbidden.
FORBIDDEN_TOOL_RE = re.compile(
    r"(?:^|[_\-\.])("
    r"update|add|remove|delete|clear|empty|replace|modify|patch|set|put|post|create|"
    r"cart|basket|checkout|order|place|buy|pay|payment|upi|cod|card|wallet|"
    r"reserve|confirm|cancel|apply|coupon|promo|submit|purchase|book"
    r")(?:$|[_\-\.])",
    re.IGNORECASE,
)

# Explicitly reviewed read-only tool allowlist for Swiggy Instamart.
INSTAMART_READ_ONLY_TOOLS = frozenset({"get_addresses", "search_products"})


class McpReadOnlyViolationError(PermissionError):
    """Raised whenever code or untrusted metadata attempts a non-allowlisted or mutating MCP tool."""


class ProviderError(RuntimeError):
    """Structured actionable error for provider discovery, auth, schema drift, timeout, or rate limits."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        provider: ProviderId,
        retry_after_s: int | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.provider = provider
        self.retry_after_s = retry_after_s


@dataclass(frozen=True)
class DiscoveredTool:
    name: str
    description: str
    input_schema: dict[str, Any]
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None


@dataclass
class ProviderSearchBatch:
    provider: ProviderId
    status: str  # ok | unavailable | timeout | rate_limited | auth_expired | capability_unmapped | error
    offers_by_item: dict[str, list[NormalizedOffer]] = field(default_factory=dict)
    fee_policy: ProviderFeePolicy | None = None
    message: str = ""
    retry_after_s: int | None = None
    discovered_tools: list[str] = field(default_factory=list)


class McpTransport(Protocol):
    """Read-only MCP transport abstraction (implemented by official Streamable HTTP SDK & offline Fake)."""

    async def initialize_and_list_tools(
        self,
        *,
        provider: ProviderId,
        endpoint: str,
        access_token: str,
        timeout_s: float,
    ) -> list[DiscoveredTool]: ...

    async def call_read_only_tool(
        self,
        *,
        provider: ProviderId,
        endpoint: str,
        access_token: str,
        tool_name: str,
        arguments: dict[str, Any],
        allowed_tools: frozenset[str],
        discovered_tools: dict[str, DiscoveredTool],
        timeout_s: float,
    ) -> Any: ...


def enforce_read_only_tool_policy(
    *,
    provider: ProviderId,
    tool_name: str,
    allowed_tools: frozenset[str],
    discovered_tools: dict[str, DiscoveredTool] | None = None,
) -> None:
    """Reject any tool that is not explicitly allowlisted or shows any mutating/destructive signal."""
    if not tool_name or not isinstance(tool_name, str):
        raise McpReadOnlyViolationError("Tool name must be a non-empty string.")
    if FORBIDDEN_TOOL_RE.search(tool_name):
        raise McpReadOnlyViolationError(
            f"Blocked forbidden mutating/payment/cart tool '{tool_name}' on {provider}."
        )
    if tool_name not in allowed_tools:
        raise McpReadOnlyViolationError(
            f"Tool '{tool_name}' is not in the reviewed read-only allowlist for {provider}."
        )
    if discovered_tools is not None:
        meta = discovered_tools.get(tool_name)
        if meta is None:
            raise ProviderError(
                "missing_capability",
                f"Required read-only tool '{tool_name}' was not advertised by {provider}'s tools/list.",
                provider=provider,
            )
        if meta.destructive_hint is True or meta.read_only_hint is False:
            raise McpReadOnlyViolationError(
                f"Tool '{tool_name}' on {provider} declared destructive/non-read-only annotations; blocked."
            )


def _extract_mcp_payload(result: Any, provider: ProviderId) -> Any:
    """Unwrap an MCP CallToolResult and fail on protocol or application-level errors (even on HTTP 200)."""
    if isinstance(result, mcp_types.CallToolResult):
        if result.is_error:
            msg = _first_text(result.content) or "Provider tool returned isError=true."
            raise ProviderError(
                "tool_error",
                sanitize_untrusted_text(msg, 200),
                provider=provider,
            )
        if result.structured_content is not None:
            payload = result.structured_content
        else:
            raw_text = _first_text(result.content)
            if not raw_text:
                raise ProviderError(
                    "schema_drift",
                    f"{provider} returned an empty response.",
                    provider=provider,
                )
            try:
                payload = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                raise ProviderError(
                    "schema_drift",
                    f"{provider} returned non-JSON text where structured data was expected.",
                    provider=provider,
                ) from exc
    elif isinstance(result, dict):
        if result.get("isError") is True:
            raise ProviderError(
                "tool_error",
                sanitize_untrusted_text(str(result.get("error") or "Tool error"), 200),
                provider=provider,
            )
        payload = result
    else:
        raise ProviderError(
            "schema_drift",
            f"Unexpected response envelope from {provider}.",
            provider=provider,
        )

    # Check application-level failure markers even when HTTP status was 200.
    if isinstance(payload, dict):
        sc = payload.get("statusCode")
        if sc is not None and sc not in (0, 200, "0", "200"):
            err_msg = sanitize_untrusted_text(
                str(
                    payload.get("statusMessage")
                    or payload.get("message")
                    or f"statusCode={sc}"
                ),
                180,
            )
            code = "auth_expired" if str(sc) in ("401", "403") else "provider_error"
            raise ProviderError(code, f"{provider} error: {err_msg}", provider=provider)
        if payload.get("success") is False:
            err_msg = sanitize_untrusted_text(
                str(
                    payload.get("error")
                    or payload.get("message")
                    or "Operation unsuccessful"
                ),
                180,
            )
            raise ProviderError(
                "provider_error", f"{provider}: {err_msg}", provider=provider
            )
    return payload


def _first_text(content: list[Any] | None) -> str:
    for block in content or []:
        if isinstance(block, mcp_types.TextContent) and block.text:
            return block.text
        if (
            isinstance(block, dict)
            and block.get("type") == "text"
            and block.get("text")
        ):
            return str(block["text"])
    return ""


def _unwrap_provider_error(
    exc: BaseException,
) -> ProviderError | McpReadOnlyViolationError | None:
    """Unwrap AnyIO TaskGroup ExceptionGroups so real ProviderError / read-only violations surface cleanly."""
    if isinstance(exc, (ProviderError, McpReadOnlyViolationError)):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            found = _unwrap_provider_error(sub)
            if found is not None:
                return found
    return None


class StreamableHttpMcpTransport:
    """Official MCP 2.3.0 Streamable HTTP transport with strict read-only guard and pagination."""

    async def initialize_and_list_tools(
        self,
        *,
        provider: ProviderId,
        endpoint: str,
        access_token: str,
        timeout_s: float,
    ) -> list[DiscoveredTool]:
        if endpoint != TRUSTED_PROVIDER_ENDPOINTS.get(provider):
            raise ProviderError(
                "untrusted_endpoint",
                f"Refused untrusted MCP endpoint for {provider}.",
                provider=provider,
            )
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json, text/event-stream",
        }
        try:
            async with (
                httpx2.AsyncClient(
                    headers=headers,
                    timeout=httpx2.Timeout(timeout_s),
                    follow_redirects=False,
                ) as http_client,
                streamable_http_client(
                    endpoint, http_client=http_client, terminate_on_close=True
                ) as streams,
            ):
                read_s, write_s = streams[0], streams[1]
                async with ClientSession(
                    read_s,
                    write_s,
                    read_timeout_seconds=timeout_s,
                    client_info=mcp_types.Implementation(
                        name="swarm-live-compare", version="1.2.0"
                    ),
                ) as sess:
                    await asyncio.wait_for(sess.initialize(), timeout=timeout_s)
                    tools: list[DiscoveredTool] = []
                    cursor: str | None = None
                    seen_cursors: set[str] = set()
                    for _ in range(20):
                        params = (
                            mcp_types.PaginatedRequestParams(cursor=cursor)
                            if cursor is not None
                            else None
                        )
                        res = await asyncio.wait_for(
                            sess.list_tools(params=params), timeout=timeout_s
                        )
                        for t in res.tools:
                            ann = getattr(t, "annotations", None)
                            input_schema = (
                                getattr(t, "input_schema", None)
                                or getattr(t, "inputSchema", None)
                                or {}
                            )
                            ro_hint = (
                                getattr(ann, "read_only_hint", None)
                                if ann is not None
                                else None
                            )
                            if ro_hint is None and ann is not None:
                                ro_hint = getattr(ann, "readOnlyHint", None)
                            dest_hint = (
                                getattr(ann, "destructive_hint", None)
                                if ann is not None
                                else None
                            )
                            if dest_hint is None and ann is not None:
                                dest_hint = getattr(ann, "destructiveHint", None)
                            tools.append(
                                DiscoveredTool(
                                    name=t.name,
                                    description=sanitize_untrusted_text(
                                        getattr(t, "description", ""), 200
                                    ),
                                    input_schema=dict(input_schema),
                                    read_only_hint=ro_hint,
                                    destructive_hint=dest_hint,
                                )
                            )
                        nxt = getattr(res, "next_cursor", None)
                        if not nxt or nxt in seen_cursors:
                            break
                        seen_cursors.add(nxt)
                        cursor = nxt
                    return tools
        except TimeoutError as exc:
            raise ProviderError(
                "timeout",
                f"{provider} timed out during tool discovery.",
                provider=provider,
            ) from exc
        except httpx2.HTTPStatusError as exc:
            raise _map_http_error(provider, exc) from exc
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(
                "transport_error",
                f"Could not connect to {provider} MCP server.",
                provider=provider,
            ) from exc

    async def call_read_only_tool(
        self,
        *,
        provider: ProviderId,
        endpoint: str,
        access_token: str,
        tool_name: str,
        arguments: dict[str, Any],
        allowed_tools: frozenset[str],
        discovered_tools: dict[str, DiscoveredTool],
        timeout_s: float,
    ) -> Any:
        if endpoint != TRUSTED_PROVIDER_ENDPOINTS.get(provider):
            raise ProviderError(
                "untrusted_endpoint",
                f"Refused untrusted MCP endpoint for {provider}.",
                provider=provider,
            )
        enforce_read_only_tool_policy(
            provider=provider,
            tool_name=tool_name,
            allowed_tools=allowed_tools,
            discovered_tools=discovered_tools,
        )
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json, text/event-stream",
        }
        try:
            async with (
                httpx2.AsyncClient(
                    headers=headers,
                    timeout=httpx2.Timeout(timeout_s),
                    follow_redirects=False,
                ) as http_client,
                streamable_http_client(
                    endpoint, http_client=http_client, terminate_on_close=True
                ) as streams,
            ):
                read_s, write_s = streams[0], streams[1]
                async with ClientSession(
                    read_s,
                    write_s,
                    read_timeout_seconds=timeout_s,
                    client_info=mcp_types.Implementation(
                        name="swarm-live-compare", version="1.2.0"
                    ),
                ) as sess:
                    await asyncio.wait_for(sess.initialize(), timeout=timeout_s)
                    res = await asyncio.wait_for(
                        sess.call_tool(
                            tool_name, arguments, read_timeout_seconds=timeout_s
                        ),
                        timeout=timeout_s,
                    )
                    return _extract_mcp_payload(res, provider)
        except (McpReadOnlyViolationError, ProviderError):
            raise
        except TimeoutError as exc:
            raise ProviderError(
                "timeout",
                f"{provider} timed out on {tool_name}.",
                provider=provider,
            ) from exc
        except httpx2.HTTPStatusError as exc:
            raise _map_http_error(provider, exc) from exc
        except BaseException as exc:  # noqa: BLE001
            unwrapped = _unwrap_provider_error(exc)
            if unwrapped is not None:
                raise unwrapped from exc
            if not isinstance(exc, Exception):
                raise
            raise ProviderError(
                "transport_error",
                f"{provider} request failed on {tool_name}.",
                provider=provider,
            ) from exc

    async def zepto_session_search(
        self,
        *,
        access_token: str,
        address_id: str,
        queries: list[str],
        allowed_tools: frozenset[str],
        discovered_tools: dict[str, DiscoveredTool],
        search_tool: str,
        address_tool: str,
        timeout_s: float,
    ) -> tuple[dict[str, Any], int | None]:
        """Run Zepto read-only location serviceability + searches within ONE MCP session.

        Resolves lat/lng from `list_saved_addresses` strictly in memory (never persisted or logged),
        calls read-only `get_location_serviceability`, and executes read-only `search_products`.
        """
        endpoint = TRUSTED_PROVIDER_ENDPOINTS["zepto"]
        service_tool = "get_location_serviceability"
        session_allowed = allowed_tools | {service_tool}
        enforce_read_only_tool_policy(
            provider="zepto",
            tool_name=search_tool,
            allowed_tools=session_allowed,
            discovered_tools=discovered_tools,
        )
        if address_tool:
            enforce_read_only_tool_policy(
                provider="zepto",
                tool_name=address_tool,
                allowed_tools=session_allowed,
                discovered_tools=discovered_tools,
            )
        if service_tool in discovered_tools:
            enforce_read_only_tool_policy(
                provider="zepto",
                tool_name=service_tool,
                allowed_tools=session_allowed,
                discovered_tools=discovered_tools,
            )

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json, text/event-stream",
        }
        eta_min: int | None = None
        results: dict[str, Any] = {}
        try:
            async with (
                httpx2.AsyncClient(
                    headers=headers,
                    timeout=httpx2.Timeout(timeout_s),
                    follow_redirects=False,
                ) as http_client,
                streamable_http_client(
                    endpoint, http_client=http_client, terminate_on_close=True
                ) as streams,
            ):
                read_s, write_s = streams[0], streams[1]
                async with ClientSession(
                    read_s,
                    write_s,
                    read_timeout_seconds=timeout_s,
                    client_info=mcp_types.Implementation(
                        name="swarm-live-compare", version="1.2.0"
                    ),
                ) as sess:
                    await asyncio.wait_for(sess.initialize(), timeout=timeout_s)
                    if address_tool and service_tool in discovered_tools:
                        r_addr = await asyncio.wait_for(
                            sess.call_tool(
                                address_tool, {}, read_timeout_seconds=timeout_s
                            ),
                            timeout=timeout_s,
                        )
                        addr_payload = _extract_mcp_payload(r_addr, "zepto")
                        raw_addrs = (
                            addr_payload.get("addresses")
                            if isinstance(addr_payload, dict)
                            else []
                        )
                        chosen = None
                        if isinstance(raw_addrs, list):
                            for entry in raw_addrs:
                                if (
                                    isinstance(entry, dict)
                                    and str(entry.get("id") or "") == address_id
                                ):
                                    chosen = entry
                                    break
                            if chosen is None and raw_addrs and not address_id:
                                chosen = raw_addrs[0]
                        if (
                            chosen
                            and chosen.get("latitude") is not None
                            and chosen.get("longitude") is not None
                        ):
                            r_srv = await asyncio.wait_for(
                                sess.call_tool(
                                    service_tool,
                                    {
                                        "latitude": float(chosen["latitude"]),
                                        "longitude": float(chosen["longitude"]),
                                    },
                                    read_timeout_seconds=timeout_s,
                                ),
                                timeout=timeout_s,
                            )
                            srv_text = _first_text(getattr(r_srv, "content", None))
                            m_eta = re.search(r"ETA:\s*(\d+)\s*min", srv_text, re.I)
                            if m_eta:
                                eta_min = int(m_eta.group(1))
                    for q in queries:
                        r_q = await asyncio.wait_for(
                            sess.call_tool(
                                search_tool,
                                {"query": q},
                                read_timeout_seconds=timeout_s,
                            ),
                            timeout=timeout_s,
                        )
                        results[q] = _extract_mcp_payload(r_q, "zepto")
                    return results, eta_min
        except (McpReadOnlyViolationError, ProviderError):
            raise
        except TimeoutError as exc:
            raise ProviderError(
                "timeout", "zepto timed out during catalog search.", provider="zepto"
            ) from exc
        except httpx2.HTTPStatusError as exc:
            raise _map_http_error("zepto", exc) from exc
        except BaseException as exc:  # noqa: BLE001
            unwrapped = _unwrap_provider_error(exc)
            if unwrapped is not None:
                raise unwrapped from exc
            if not isinstance(exc, Exception):
                raise
            raise ProviderError(
                "transport_error", "zepto session search failed.", provider="zepto"
            ) from exc


def _map_http_error(provider: ProviderId, exc: httpx2.HTTPStatusError) -> ProviderError:
    st = exc.response.status_code
    if st in (401, 403):
        return ProviderError(
            "auth_expired",
            f"{provider} authorization expired or missing permissions. Reconnect your account.",
            provider=provider,
        )
    if st == 429:
        ra_raw = exc.response.headers.get("retry-after", "")
        ra = int(ra_raw) if ra_raw.isdigit() else 5
        return ProviderError(
            "rate_limited",
            f"{provider} rate limit reached. Retry after {ra}s.",
            provider=provider,
            retry_after_s=ra,
        )
    return ProviderError(
        "provider_unavailable",
        f"{provider} returned HTTP {st}.",
        provider=provider,
    )


# ---- OAuth 2.1 + PKCE S256 + RFC 9728 / RFC 7591 ----


# Strictly least-privilege read-only OAuth scopes per provider (verified 2026-12-18).
# Explicitly excludes Zepto's tools:write, cart:manage, order:manage, and checkout:manage scopes.
PROVIDER_READ_ONLY_SCOPES: dict[ProviderId, tuple[str, ...]] = {
    "instamart": ("mcp:tools",),
    "zepto": (
        "tools:read",
        "dev.ucp.shopping.catalog.search:read",
        "dev.ucp.shopping.catalog.lookup:read",
        "dev.ucp.common.location.search:read",
        "dev.ucp.common.location.lookup:read",
    ),
}


def select_least_privilege_scope(
    provider: ProviderId, scopes_supported: list[str]
) -> str:
    preferred = PROVIDER_READ_ONLY_SCOPES[provider]
    if not scopes_supported:
        return " ".join(preferred)
    supported_set = set(scopes_supported)
    chosen = [s for s in preferred if s in supported_set]
    return " ".join(chosen) if chosen else ""


def generate_pkce_s256() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def callback_url_for(
    provider: ProviderId, fallback_base: str = "http://localhost:8765"
) -> str:
    base = os.getenv("SWARM_LIVE_CALLBACK_BASE", "").strip().rstrip("/")
    if not base:
        app_origin = os.getenv("APP_ORIGIN", "").split(",")[0].strip().rstrip("/")
        base = app_origin or fallback_base.rstrip("/")
    return f"{base}/api/compare/oauth/{provider}/callback"


def validate_callback_url(provider: ProviderId, url: str) -> dict[str, Any]:
    parsed = urlparse(url)
    is_local = parsed.hostname in ("localhost", "127.0.0.1")
    deployed = os.getenv("SWARM_DEPLOYED", "0").strip() == "1"
    warnings: list[str] = []
    if deployed and parsed.scheme != "https":
        warnings.append("Production OAuth callbacks require HTTPS.")
    if provider == "instamart":
        if deployed:
            warnings.append(
                "Production Swiggy Instamart redirect URIs require Swiggy Builders approval at mcp.swiggy.com/builders/access/."
            )
        elif not is_local:
            warnings.append(
                "Swiggy local development permits http://localhost without approval."
            )
    elif provider == "zepto":
        if not is_local and url not in ZEPTO_WHITELISTED_REDIRECTS:
            warnings.append(
                "Production callback URL is not in Zepto's default whitelisted redirect URIs (github.com/zeptonow/mcp); "
                "request allowlisting via a GitHub issue on zeptonow/mcp before public rollout."
            )
    return {
        "callback_url": url,
        "is_local": is_local,
        "warnings": warnings,
    }


class OAuthClient(Protocol):
    async def discover_metadata(self, provider: ProviderId) -> dict[str, Any]: ...
    async def register_client_if_needed(
        self, provider: ProviderId, meta: dict[str, Any], redirect_uri: str
    ) -> str: ...
    async def exchange_code(
        self,
        *,
        provider: ProviderId,
        meta: dict[str, Any],
        client_id: str,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> dict[str, Any]: ...
    async def revoke_token(
        self, *, provider: ProviderId, meta: dict[str, Any], tokens: dict[str, Any]
    ) -> bool: ...


class LiveOAuthClient:
    """Real OAuth 2.1 client using RFC 9728 protected-resource discovery, RFC 7591 DCR, and PKCE S256."""

    def _validate_https(self, url: str, provider: ProviderId, label: str) -> str:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ProviderError(
                "oauth_discovery_failed",
                f"{provider} returned invalid non-HTTPS {label} endpoint.",
                provider=provider,
            )
        return url

    async def discover_metadata(self, provider: ProviderId) -> dict[str, Any]:
        endpoint = TRUSTED_PROVIDER_ENDPOINTS[provider]
        parsed = urlparse(endpoint)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        prm_url = f"{origin}/.well-known/oauth-protected-resource{parsed.path}"
        fallback_prm = f"{origin}/.well-known/oauth-protected-resource"
        async with httpx2.AsyncClient(
            timeout=httpx2.Timeout(6.0), follow_redirects=False
        ) as c:
            auth_server = origin
            resource_id = endpoint
            prm_scopes: list[str] = []
            for url in (prm_url, fallback_prm):
                try:
                    r = await c.get(url, headers={"Accept": "application/json"})
                    if r.status_code == 200:
                        body = r.json()
                        if isinstance(body.get("resource"), str) and body[
                            "resource"
                        ].startswith("https://"):
                            resource_id = body["resource"].rstrip("/")
                        if isinstance(body.get("scopes_supported"), list):
                            prm_scopes = [str(s) for s in body["scopes_supported"]]
                        servers = body.get("authorization_servers") or []
                        if servers and isinstance(servers[0], str):
                            auth_server = self._validate_https(
                                servers[0].rstrip("/"), provider, "authorization_server"
                            )
                            break
                except Exception:  # noqa: BLE001
                    logger.debug("PRM discovery fallback for %s", provider)

            # RFC 8414 Section 3: insert /.well-known/oauth-authorization-server BEFORE any issuer path component.
            as_parsed = urlparse(auth_server)
            as_origin = f"{as_parsed.scheme}://{as_parsed.netloc}"
            as_path = as_parsed.path.rstrip("/")
            as_candidates = (
                [
                    f"{as_origin}/.well-known/oauth-authorization-server{as_path}",
                    f"{as_origin}/.well-known/oauth-authorization-server",
                ]
                if as_path
                else [f"{as_origin}/.well-known/oauth-authorization-server"]
            )
            meta: dict[str, Any] | None = None
            last_status = 0
            for as_meta_url in as_candidates:
                try:
                    r = await c.get(as_meta_url, headers={"Accept": "application/json"})
                    last_status = r.status_code
                    if r.status_code == 200:
                        meta = r.json()
                        break
                except Exception:  # noqa: BLE001
                    logger.debug(
                        "AS metadata fallback for %s: %s", provider, as_meta_url
                    )
            if meta is None:
                raise ProviderError(
                    "oauth_discovery_failed",
                    f"{provider} OAuth metadata unavailable (HTTP {last_status or 'network error'}).",
                    provider=provider,
                )

        auth_ep = self._validate_https(
            str(meta.get("authorization_endpoint", "")),
            provider,
            "authorization_endpoint",
        )
        token_ep = self._validate_https(
            str(meta.get("token_endpoint", "")), provider, "token_endpoint"
        )
        reg_ep = (
            self._validate_https(
                str(meta["registration_endpoint"]), provider, "registration_endpoint"
            )
            if meta.get("registration_endpoint")
            else ""
        )
        rev_ep = (
            self._validate_https(
                str(meta["revocation_endpoint"]), provider, "revocation_endpoint"
            )
            if meta.get("revocation_endpoint")
            else ""
        )
        scopes_supported = list(meta.get("scopes_supported") or prm_scopes)
        return {
            "issuer": str(meta.get("issuer") or auth_server),
            "resource": resource_id,
            "authorization_endpoint": auth_ep,
            "token_endpoint": token_ep,
            "registration_endpoint": reg_ep,
            "revocation_endpoint": rev_ep,
            "scopes_supported": scopes_supported,
            "requested_scope": select_least_privilege_scope(provider, scopes_supported),
            "code_challenge_methods_supported": list(
                meta.get("code_challenge_methods_supported") or ["S256"]
            ),
        }

    async def register_client_if_needed(
        self, provider: ProviderId, meta: dict[str, Any], redirect_uri: str
    ) -> str:
        env_key = f"SWARM_{provider.upper()}_CLIENT_ID"
        static_id = os.getenv(env_key, "").strip()
        if static_id:
            return static_id
        reg_ep = meta.get("registration_endpoint")
        if not reg_ep:
            raise ProviderError(
                "client_registration_required",
                f"{provider} requires pre-registered {env_key} (no dynamic registration endpoint advertised).",
                provider=provider,
            )
        async with httpx2.AsyncClient(
            timeout=httpx2.Timeout(6.0), follow_redirects=False
        ) as c:
            r = await c.post(
                reg_ep,
                json={
                    "client_name": "SWARM Read-Only Price Compare",
                    "redirect_uris": [redirect_uri],
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "token_endpoint_auth_method": "none",
                    **(
                        {"scope": meta["requested_scope"]}
                        if meta.get("requested_scope")
                        else {}
                    ),
                },
            )
            if r.status_code not in (200, 201):
                detail = sanitize_untrusted_text(r.text, 180)
                raise ProviderError(
                    "client_registration_failed",
                    f"{provider} rejected OAuth client registration for {redirect_uri} (HTTP {r.status_code}): {detail}",
                    provider=provider,
                )
            cid = str(r.json().get("client_id", "")).strip()
            if not cid:
                raise ProviderError(
                    "client_registration_failed",
                    f"{provider} registration returned no client_id.",
                    provider=provider,
                )
            return cid

    async def exchange_code(
        self,
        *,
        provider: ProviderId,
        meta: dict[str, Any],
        client_id: str,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> dict[str, Any]:
        form = {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
            "resource": meta["resource"],  # RFC 8707 audience binding
        }
        async with httpx2.AsyncClient(
            timeout=httpx2.Timeout(8.0), follow_redirects=False
        ) as c:
            r = await c.post(meta["token_endpoint"], data=form)
            if r.status_code != 200:
                raise ProviderError(
                    "token_exchange_failed",
                    f"{provider} token exchange failed (HTTP {r.status_code}). Reconnect and try again.",
                    provider=provider,
                )
            tok = r.json()
        access = str(tok.get("access_token", "")).strip()
        if not access:
            raise ProviderError(
                "token_exchange_failed",
                f"{provider} did not return an access_token.",
                provider=provider,
            )
        expires_in = int(tok.get("expires_in", 3600))
        return {
            "access_token": access,
            "refresh_token": str(tok.get("refresh_token", "")),
            "token_type": str(tok.get("token_type", "Bearer")),
            "scope": str(tok.get("scope", "")),
            "expires_at": time.time() + max(60, expires_in),
            "client_id": client_id,
            "revocation_endpoint": meta.get("revocation_endpoint", ""),
        }

    async def revoke_token(
        self, *, provider: ProviderId, meta: dict[str, Any], tokens: dict[str, Any]
    ) -> bool:
        rev_ep = tokens.get("revocation_endpoint") or meta.get("revocation_endpoint")
        if not rev_ep:
            return False
        token_val = tokens.get("refresh_token") or tokens.get("access_token")
        if not token_val:
            return False
        try:
            async with httpx2.AsyncClient(
                timeout=httpx2.Timeout(4.0), follow_redirects=False
            ) as c:
                r = await c.post(
                    rev_ep,
                    data={
                        "token": token_val,
                        "client_id": tokens.get("client_id", ""),
                    },
                )
                return r.status_code in (200, 204)
        except Exception:  # noqa: BLE001
            return False


def build_authorize_url(
    *,
    authorization_endpoint: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    resource: str,
    scope: str = "",
) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "resource": resource,
    }
    if scope:
        params["scope"] = scope
    return f"{authorization_endpoint}?{urlencode(params)}"


# ---- Price & Address Normalization Helpers ----


def mask_address_label(
    *,
    tag: str = "",
    locality: str = "",
    city: str = "",
    pin_code: str = "",
    address_line: str = "",
) -> tuple[str, str, str]:
    """Build a privacy-safe masked destination label (never keeping apartment/door/phone/raw coordinates)."""
    pin = re.sub(r"\D", "", pin_code or "")
    if not pin and address_line:
        m = re.search(r"\b(\d{6})\b", address_line)
        if m:
            pin = m.group(1)
    loc = sanitize_untrusted_text(locality, 60)
    cty = sanitize_untrusted_text(city, 40)
    if not loc and address_line:
        # Take only the penultimate coarse segment (locality), stripping door/flat/street prefix.
        parts = [
            sanitize_untrusted_text(p, 48)
            for p in re.split(r"[,;\n]+", address_line)
            if p.strip()
        ]
        # Filter out numeric-heavy flat/floor prefixes and 6-digit PIN tokens
        coarse = [
            p
            for p in parts
            if not re.match(r"^(?:flat|apt|house|floor|door|plot|no\.?|\d+)\b", p, re.I)
            and not re.fullmatch(r"\d{6}", p)
        ]
        if len(coarse) >= 2:
            loc, cty = coarse[-2], cty or coarse[-1]
        elif coarse:
            loc = coarse[-1]
    label_parts = [p for p in (sanitize_untrusted_text(tag, 20), loc, cty) if p]
    if pin:
        label_parts.append(f"PIN {pin}")
    masked = " · ".join(label_parts) if label_parts else "Saved delivery area"
    return masked[:120], loc, pin


def parse_price_to_paise(raw_value: Any, *, unit: str = "rupees") -> int | None:
    """Parse verified numeric price into integer paise without float precision drift."""
    if raw_value is None or isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, dict):
        # Support structured envelopes like {"offer_price": 55, "units": 55, "nanos": 0}
        if "units" in raw_value:
            units = int(raw_value.get("units") or 0)
            nanos = int(raw_value.get("nanos") or 0)
            val = Decimal(units) + (Decimal(nanos) / Decimal(1_000_000_000))
            return int((val * 100).to_integral_value())
        for k in (
            "offer_price",
            "selling_price",
            "sellingPrice",
            "final_price",
            "price",
            "mrp",
        ):
            if k in raw_value and raw_value[k] is not None:
                return parse_price_to_paise(raw_value[k], unit=unit)
        return None
    s = str(raw_value).strip().replace("₹", "").replace(",", "")
    if not s:
        return None
    try:
        dec = Decimal(s)
    except InvalidOperation:
        return None
    if dec <= 0:
        return None
    if unit == "paise":
        return int(dec.to_integral_value())
    return int((dec * Decimal(100)).to_integral_value())


# ---- Swiggy Instamart Read-Only Adapter ----


def parse_instamart_addresses(payload: Any) -> list[MaskedDestination]:
    """Parse Swiggy Instamart `get_addresses` payload into masked destinations."""
    root = payload.get("data", payload) if isinstance(payload, dict) else payload
    raw_list = (
        root.get("addresses")
        if isinstance(root, dict)
        else (root if isinstance(root, list) else None)
    )
    if not isinstance(raw_list, list):
        raise ProviderError(
            "schema_drift",
            "Swiggy Instamart get_addresses response did not contain an addresses list.",
            provider="instamart",
        )
    out: list[MaskedDestination] = []
    for entry in raw_list:
        if not isinstance(entry, dict):
            continue
        aid = str(entry.get("id") or entry.get("addressId") or "").strip()
        if not aid:
            continue
        masked, loc, pin = mask_address_label(
            tag=str(
                entry.get("annotation")
                or entry.get("category")
                or entry.get("tag")
                or ""
            ),
            locality=str(entry.get("area") or entry.get("locality") or ""),
            city=str(entry.get("city") or ""),
            pin_code=str(entry.get("pincode") or entry.get("pinCode") or ""),
            address_line=str(entry.get("addressLine") or entry.get("address") or ""),
        )
        out.append(
            MaskedDestination(
                provider="instamart",
                address_id=aid,
                masked_label=masked,
                locality=loc,
                city=sanitize_untrusted_text(str(entry.get("city") or ""), 40),
                pin_code=pin,
                geo_fingerprint=str(entry.get("geoFingerprint") or ""),
            )
        )
    return out


def parse_instamart_products(
    payload: Any,
    *,
    location_ref: str,
    ttl_minutes: int = 10,
) -> list[NormalizedOffer]:
    """Parse Swiggy Instamart `search_products` response preserving variations, spinId, skuId,
    and keeping `similarProducts` strictly separate from primary matches.
    """
    root = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(root, dict):
        raise ProviderError(
            "schema_drift",
            "Swiggy Instamart search_products returned an unexpected envelope.",
            provider="instamart",
        )
    primary = root.get("products")
    similar = root.get("similarProducts") or []
    if primary is None and not similar:
        raise ProviderError(
            "schema_drift",
            "Swiggy Instamart search_products missing 'products' list.",
            provider="instamart",
        )
    primary_list = primary if isinstance(primary, list) else []
    similar_list = similar if isinstance(similar, list) else []

    observed = now_ist()
    obs_s = iso_ist(observed)
    exp_s = iso_ist(observed + timedelta(minutes=ttl_minutes))
    price_unit = str(root.get("priceUnit") or "rupees").lower()

    offers: list[NormalizedOffer] = []
    for bucket, plist in (("primary", primary_list), ("similar", similar_list)):
        for prod in plist:
            if not isinstance(prod, dict):
                continue
            prod_id = str(
                prod.get("productId") or prod.get("product_id") or prod.get("id") or ""
            ).strip()
            prod_brand = sanitize_untrusted_text(
                str(prod.get("brand") or prod.get("brandName") or ""), 60
            )
            prod_title = sanitize_untrusted_text(
                str(
                    prod.get("displayName")
                    or prod.get("name")
                    or prod.get("title")
                    or ""
                ),
                140,
            )
            variations = prod.get("variations")
            if not isinstance(variations, list) or not variations:
                variations = [prod]
            for var in variations:
                if not isinstance(var, dict):
                    continue
                spin_id = str(var.get("spinId") or var.get("spin_id") or "").strip()
                sku_id = str(var.get("skuId") or var.get("sku_id") or "").strip()
                var_id = str(var.get("id") or spin_id or sku_id or prod_id).strip()
                if not var_id:
                    continue
                title = sanitize_untrusted_text(
                    str(var.get("displayName") or var.get("name") or prod_title), 140
                )
                if not title:
                    continue
                brand = sanitize_untrusted_text(
                    str(var.get("brand") or var.get("brandName") or prod_brand), 60
                )
                variant_label = sanitize_untrusted_text(
                    str(var.get("variant") or var.get("flavor") or ""), 60
                )
                # Price extraction: distinguish selling/offer price from MRP!
                price_obj = var.get("price")
                if isinstance(price_obj, dict):
                    raw_sell = next(
                        (
                            price_obj[k]
                            for k in (
                                "offerPrice",
                                "offer_price",
                                "sellingPrice",
                                "selling_price",
                                "store_price",
                                "mrp",
                            )
                            if price_obj.get(k) is not None
                        ),
                        None,
                    )
                    selling_paise = parse_price_to_paise(raw_sell, unit=price_unit)
                    mrp_paise = parse_price_to_paise(
                        price_obj.get("mrp"), unit=price_unit
                    )
                else:
                    selling_paise = parse_price_to_paise(
                        var.get("offerPrice")
                        or var.get("sellingPrice")
                        or var.get("selling_price")
                        or price_obj,
                        unit=price_unit,
                    )
                    mrp_paise = parse_price_to_paise(var.get("mrp"), unit=price_unit)

                if selling_paise is None:
                    continue

                qty_text = str(
                    var.get("quantityDescription")
                    or var.get("quantity")
                    or var.get("packSize")
                    or title
                )
                parsed_pack = parse_pack_spec_from_text(
                    qty_text
                ) or parse_pack_spec_from_text(title)
                if parsed_pack:
                    pack_count, unit_size, unit_name = parsed_pack
                else:
                    pack_count, unit_size, unit_name = 1, Decimal(1), "count"
                norm_amt, norm_unit = normalize_unit_amount(
                    unit_size, unit_name, pack_count
                )

                inv = (
                    var.get("inventory")
                    if isinstance(var.get("inventory"), dict)
                    else {}
                )
                in_stock_raw = var.get("isInStockAndAvailable")
                if in_stock_raw is None:
                    in_stock_raw = var.get("variantInStock")
                if in_stock_raw is None:
                    in_stock_raw = var.get("inStock")
                if in_stock_raw is None:
                    in_stock_raw = inv.get("in_stock", var.get("available", True))
                in_stock = bool(in_stock_raw)

                stock_qty_raw = inv.get("total", var.get("stockQty"))
                stock_qty = (
                    int(stock_qty_raw)
                    if isinstance(stock_qty_raw, int) and stock_qty_raw >= 0
                    else None
                )

                max_qty_raw = var.get(
                    "maxQuantity",
                    var.get("maxAllowedQuantity", var.get("maxOrderQty")),
                )
                max_order_qty = (
                    int(max_qty_raw)
                    if isinstance(max_qty_raw, int) and max_qty_raw >= 1
                    else None
                )

                eta_min = var.get("etaMinMinutes", root.get("etaMinMinutes"))
                eta_max = var.get("etaMaxMinutes", root.get("etaMaxMinutes"))
                sla_obj = var.get("sla")
                if (
                    eta_max is None
                    and isinstance(sla_obj, dict)
                    and str(sla_obj.get("unit") or "").upper().startswith("MIN")
                ):
                    try:
                        sla_v = int(float(str(sla_obj.get("value"))))
                        eta_min, eta_max = sla_v, sla_v
                    except (ValueError, TypeError):
                        pass
                if eta_max is None and isinstance(root.get("slaMinutes"), int):
                    eta_min = root["slaMinutes"]
                    eta_max = root["slaMinutes"]

                diet_raw = var.get("dietaryTags", prod.get("dietaryTags"))
                veg_cls = str(var.get("vegClassifier") or "").upper()
                if isinstance(diet_raw, list):
                    dietary_tags: list[str] | None = [
                        sanitize_untrusted_text(str(x), 30).lower() for x in diet_raw
                    ]
                elif veg_cls == "VEG":
                    dietary_tags = ["vegetarian"]
                elif veg_cls in ("NONVEG", "NON_VEG"):
                    dietary_tags = ["non-vegetarian"]
                elif isinstance(var.get("isVeg"), bool):
                    dietary_tags = (
                        ["vegetarian"] if var["isVeg"] else ["non-vegetarian"]
                    )
                else:
                    dietary_tags = None

                unknowns: list[str] = []
                if stock_qty is None:
                    unknowns.append("stock_qty")
                if max_order_qty is None:
                    unknowns.append("max_order_qty")
                if dietary_tags is None:
                    unknowns.append("dietary_tags")
                if eta_max is None:
                    unknowns.append("eta")
                if mrp_paise is None:
                    unknowns.append("mrp")

                offers.append(
                    NormalizedOffer(
                        provider="instamart",
                        offer_id=f"instamart:{spin_id or sku_id or var_id}",
                        product_id=prod_id or var_id,
                        variant_id=var_id,
                        spin_id=spin_id,
                        sku_id=sku_id,
                        title=title,
                        brand=brand,
                        variant=variant_label,
                        pack_count=pack_count,
                        unit_size=float(unit_size),
                        unit=unit_name,
                        normalized_amount=norm_amt,
                        normalized_unit=norm_unit,
                        selling_price_paise=selling_paise,
                        mrp_paise=mrp_paise,
                        in_stock=in_stock,
                        stock_qty=stock_qty,
                        max_order_qty=max_order_qty,
                        dietary_tags=dietary_tags,
                        is_individual_serving=var.get("isIndividualServing")
                        if isinstance(var.get("isIndividualServing"), bool)
                        else None,
                        restrictions=[
                            sanitize_untrusted_text(str(r), 80)
                            for r in (var.get("restrictions") or [])
                        ],
                        location_ref=location_ref,
                        eta_min_minutes=int(eta_min)
                        if isinstance(eta_min, int)
                        else None,
                        eta_max_minutes=int(eta_max)
                        if isinstance(eta_max, int)
                        else None,
                        observed_at=obs_s,
                        expires_at=exp_s,
                        source_bucket="primary" if bucket == "primary" else "similar",
                        unknown_fields=unknowns,
                    )
                )
    return offers


# ---- Zepto Read-Only Adapter (strict schema & capability verification — never reuses Swiggy names) ----


@dataclass(frozen=True)
class ZeptoVerifiedMapping:
    """Explicitly configured Zepto read-only tool contract verified from live `tools/list`."""

    address_tool: str = ""
    search_tool: str = ""
    search_query_param: str = "query"
    search_address_param: str = ""
    price_unit: str = (
        "rupees"  # "rupees" or "paise" — never guessed without verification
    )

    @classmethod
    def from_env(cls) -> ZeptoVerifiedMapping:
        return cls(
            address_tool=os.getenv("SWARM_ZEPTO_ADDRESS_TOOL", "").strip(),
            search_tool=os.getenv("SWARM_ZEPTO_SEARCH_TOOL", "").strip(),
            search_query_param=os.getenv("SWARM_ZEPTO_QUERY_PARAM", "query").strip()
            or "query",
            search_address_param=os.getenv("SWARM_ZEPTO_ADDRESS_PARAM", "").strip(),
            price_unit=os.getenv("SWARM_ZEPTO_PRICE_UNIT", "").strip().lower(),
        )

    def is_mapped(self) -> bool:
        return bool(self.search_tool and self.price_unit in ("rupees", "paise"))

    def allowed_tools(self) -> frozenset[str]:
        return frozenset(t for t in (self.address_tool, self.search_tool) if t)


def parse_zepto_addresses(payload: Any) -> list[MaskedDestination]:
    root = payload.get("data", payload) if isinstance(payload, dict) else payload
    raw_list = (
        root.get("addresses") or root.get("savedAddresses") or root.get("items")
        if isinstance(root, dict)
        else (root if isinstance(root, list) else None)
    )
    if not isinstance(raw_list, list):
        raise ProviderError(
            "schema_drift",
            "Zepto address tool did not return a recognized addresses list.",
            provider="zepto",
        )
    out: list[MaskedDestination] = []
    for entry in raw_list:
        if not isinstance(entry, dict):
            continue
        aid = str(entry.get("id") or entry.get("address_id") or "").strip()
        if not aid:
            continue
        city_val = str(entry.get("city") or entry.get("addressLocality") or "")
        loc_val = str(
            entry.get("locality")
            or entry.get("subLocality")
            or entry.get("addressLocality")
            or ""
        )
        masked, loc, pin = mask_address_label(
            tag=str(entry.get("label") or entry.get("type") or ""),
            locality=loc_val,
            city=city_val,
            pin_code=str(entry.get("pincode") or entry.get("postalCode") or ""),
            address_line=str(
                entry.get("formattedAddress")
                or entry.get("addressLine")
                or entry.get("address")
                or ""
            ),
        )
        out.append(
            MaskedDestination(
                provider="zepto",
                address_id=aid,
                masked_label=masked,
                locality=loc,
                city=sanitize_untrusted_text(city_val, 40),
                pin_code=pin,
                geo_fingerprint=str(entry.get("geoFingerprint") or ""),
            )
        )
    return out


def parse_zepto_products(
    payload: Any,
    *,
    price_unit: str,
    location_ref: str,
    ttl_minutes: int = 10,
    default_eta_minutes: int | None = None,
) -> list[NormalizedOffer]:
    if price_unit not in ("rupees", "paise"):
        raise ProviderError(
            "capability_unmapped",
            "Zepto price unit is unverified. Set SWARM_ZEPTO_PRICE_UNIT after inspecting live responses.",
            provider="zepto",
        )
    root = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(root, dict):
        raise ProviderError(
            "schema_drift",
            "Zepto search response was not a JSON object.",
            provider="zepto",
        )
    raw_items = root.get("items") if "items" in root else root.get("products")
    if not isinstance(raw_items, list):
        raise ProviderError(
            "schema_drift",
            "Zepto search response missing 'items'/'products' list.",
            provider="zepto",
        )
    observed = now_ist()
    obs_s = iso_ist(observed)
    exp_s = iso_ist(observed + timedelta(minutes=ttl_minutes))
    offers: list[NormalizedOffer] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        pid = str(
            item.get("productId")
            or item.get("storeProductId")
            or item.get("product_id")
            or item.get("id")
            or ""
        ).strip()
        vid = str(
            item.get("productVariantId")
            or item.get("variantId")
            or item.get("variant_id")
            or item.get("skuId")
            or pid
        ).strip()
        title = sanitize_untrusted_text(
            str(item.get("name") or item.get("title") or ""), 140
        )
        if not vid or not title:
            continue
        selling_paise = parse_price_to_paise(
            item.get("sellingPrice")
            if item.get("sellingPrice") is not None
            else item.get("discountedSellingPrice", item.get("price")),
            unit=price_unit,
        )
        mrp_paise = parse_price_to_paise(item.get("mrp"), unit=price_unit)
        if selling_paise is None:
            continue
        pack_text = str(
            item.get("packSize") or item.get("packsize") or item.get("weight") or title
        )
        parsed = parse_pack_spec_from_text(pack_text) or parse_pack_spec_from_text(
            title
        )
        if parsed:
            pack_count, unit_size, unit_name = parsed
        else:
            pack_count, unit_size, unit_name = 1, Decimal(1), "count"
        norm_amt, norm_unit = normalize_unit_amount(unit_size, unit_name, pack_count)

        stock_qty = item.get("availableQuantity")
        stock_qty = (
            int(stock_qty) if isinstance(stock_qty, int) and stock_qty >= 0 else None
        )
        if "available" in item:
            in_stock = bool(item["available"])
        elif "outOfStock" in item:
            in_stock = not bool(item["outOfStock"])
        elif stock_qty is not None:
            in_stock = stock_qty > 0
        else:
            in_stock = True
        max_qty = item.get("maxAllowedQuantity", item.get("maxOrderQuantity"))
        max_order_qty = (
            int(max_qty) if isinstance(max_qty, int) and max_qty >= 1 else None
        )
        eta_min = item.get(
            "etaMinMinutes", root.get("etaMinMinutes", default_eta_minutes)
        )
        eta_max = item.get(
            "etaMaxMinutes", root.get("etaMaxMinutes", default_eta_minutes)
        )

        diet_raw = item.get("dietaryTags")
        dietary_tags = (
            [sanitize_untrusted_text(str(x), 30).lower() for x in diet_raw]
            if isinstance(diet_raw, list)
            else None
        )
        unknowns: list[str] = []
        if stock_qty is None:
            unknowns.append("stock_qty")
        if max_order_qty is None:
            unknowns.append("max_order_qty")
        if dietary_tags is None:
            unknowns.append("dietary_tags")
        if eta_max is None:
            unknowns.append("eta")
        if mrp_paise is None:
            unknowns.append("mrp")

        offers.append(
            NormalizedOffer(
                provider="zepto",
                offer_id=f"zepto:{vid}",
                product_id=pid or vid,
                variant_id=vid,
                sku_id=str(item.get("skuId") or vid),
                title=title,
                brand=sanitize_untrusted_text(str(item.get("brand") or ""), 60),
                variant=sanitize_untrusted_text(str(item.get("variant") or ""), 60),
                pack_count=pack_count,
                unit_size=float(unit_size),
                unit=unit_name,
                normalized_amount=norm_amt,
                normalized_unit=norm_unit,
                selling_price_paise=selling_paise,
                mrp_paise=mrp_paise,
                in_stock=in_stock,
                stock_qty=stock_qty,
                max_order_qty=max_order_qty,
                dietary_tags=dietary_tags,
                is_individual_serving=item.get("isIndividualServing")
                if isinstance(item.get("isIndividualServing"), bool)
                else None,
                location_ref=location_ref,
                eta_min_minutes=int(eta_min) if isinstance(eta_min, int) else None,
                eta_max_minutes=int(eta_max) if isinstance(eta_max, int) else None,
                observed_at=obs_s,
                expires_at=exp_s,
                source_bucket="similar" if item.get("isSimilar") else "primary",
                unknown_fields=unknowns,
            )
        )
    return offers


# ---- High-Level Concurrent Read-Only Provider Service ----


class LiveProviderService:
    """Coordinates read-only MCP discovery, destination listing, and bounded concurrent product search."""

    def __init__(
        self,
        *,
        transport: McpTransport | None = None,
        oauth: OAuthClient | None = None,
        zepto_mapping: ZeptoVerifiedMapping | None = None,
    ):
        self.transport: McpTransport = transport or StreamableHttpMcpTransport()
        self.oauth: OAuthClient = oauth or LiveOAuthClient()
        self._zepto_override = zepto_mapping

    @property
    def zepto_mapping(self) -> ZeptoVerifiedMapping:
        return self._zepto_override or ZeptoVerifiedMapping.from_env()

    def _timeout(self) -> float:
        try:
            return max(1.0, min(20.0, float(os.getenv("SWARM_LIVE_TIMEOUT_S", "8.0"))))
        except ValueError:
            return 8.0

    async def discover_capabilities(
        self, provider: ProviderId, access_token: str
    ) -> dict[str, DiscoveredTool]:
        tools = await self.transport.initialize_and_list_tools(
            provider=provider,
            endpoint=TRUSTED_PROVIDER_ENDPOINTS[provider],
            access_token=access_token,
            timeout_s=self._timeout(),
        )
        return {t.name: t for t in tools}

    async def list_destinations(
        self, provider: ProviderId, access_token: str
    ) -> list[MaskedDestination]:
        discovered = await self.discover_capabilities(provider, access_token)
        timeout = self._timeout()
        endpoint = TRUSTED_PROVIDER_ENDPOINTS[provider]
        if provider == "instamart":
            payload = await self.transport.call_read_only_tool(
                provider="instamart",
                endpoint=endpoint,
                access_token=access_token,
                tool_name="get_addresses",
                arguments={"page": 1, "pageSize": 10},
                allowed_tools=INSTAMART_READ_ONLY_TOOLS,
                discovered_tools=discovered,
                timeout_s=timeout,
            )
            return parse_instamart_addresses(payload)

        zmap = self.zepto_mapping
        if not zmap.is_mapped():
            raise ProviderError(
                "capability_unmapped",
                "Zepto read-only tool mapping is not yet verified for this environment. "
                "Run `python scripts/discover_mcp.py --provider zepto` with an authorized token and configure SWARM_ZEPTO_* env vars.",
                provider="zepto",
            )
        if not zmap.address_tool:
            return []
        payload = await self.transport.call_read_only_tool(
            provider="zepto",
            endpoint=endpoint,
            access_token=access_token,
            tool_name=zmap.address_tool,
            arguments={},
            allowed_tools=zmap.allowed_tools(),
            discovered_tools=discovered,
            timeout_s=timeout,
        )
        return parse_zepto_addresses(payload)

    async def _call_with_retry(self, fn):
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                return await fn()
            except ProviderError as exc:
                last_exc = exc
                if (
                    exc.code in ("rate_limited", "timeout", "provider_unavailable")
                    and attempt == 0
                ):
                    delay = min(3.0, float(exc.retry_after_s or 0.4))
                    await asyncio.sleep(delay)
                    continue
                raise
        raise last_exc  # pragma: no cover

    async def search_provider_items(
        self,
        *,
        provider: ProviderId,
        access_token: str,
        destination: MaskedDestination | None,
        items: list[tuple[str, str]],  # [(item_id, query)]
    ) -> ProviderSearchBatch:
        """Deduplicate queries and fetch read-only catalog offers for one provider."""
        timeout = self._timeout()
        endpoint = TRUSTED_PROVIDER_ENDPOINTS[provider]
        try:
            discovered = await self._call_with_retry(
                lambda: self.discover_capabilities(provider, access_token)
            )
        except ProviderError as exc:
            return ProviderSearchBatch(
                provider=provider,
                status=exc.code,
                message=exc.message,
                retry_after_s=exc.retry_after_s,
            )

        if provider == "instamart":
            if not destination or not destination.address_id:
                return ProviderSearchBatch(
                    provider=provider,
                    status="missing_destination",
                    message="Select an Instamart delivery address before searching.",
                    discovered_tools=sorted(discovered.keys()),
                )
            allowed = INSTAMART_READ_ONLY_TOOLS
            search_tool = "search_products"
        else:
            zmap = self.zepto_mapping
            if not zmap.is_mapped():
                return ProviderSearchBatch(
                    provider="zepto",
                    status="capability_unmapped",
                    message=(
                        "Zepto connected, but read-only search schema mapping is not yet verified. "
                        "Inspect tools via scripts/discover_mcp.py --provider zepto."
                    ),
                    discovered_tools=sorted(discovered.keys()),
                )
            allowed = zmap.allowed_tools()
            search_tool = zmap.search_tool

        # Deduplicate identical queries within the batch
        unique_queries = list(dict.fromkeys(q.strip() for _, q in items if q.strip()))
        sem = asyncio.Semaphore(4)
        results_by_query: dict[str, list[NormalizedOffer]] = {}

        async def _fetch_one(q: str):
            async with sem:
                if provider == "instamart":
                    args = {"addressId": destination.address_id, "query": q}  # type: ignore[union-attr]
                else:
                    args = {self.zepto_mapping.search_query_param: q}
                    if self.zepto_mapping.search_address_param and destination:
                        args[self.zepto_mapping.search_address_param] = (
                            destination.address_id
                        )
                payload = await self._call_with_retry(
                    lambda: self.transport.call_read_only_tool(
                        provider=provider,
                        endpoint=endpoint,
                        access_token=access_token,
                        tool_name=search_tool,
                        arguments=args,
                        allowed_tools=allowed,
                        discovered_tools=discovered,
                        timeout_s=timeout,
                    )
                )
                loc_ref = destination.masked_label if destination else ""
                if provider == "instamart":
                    results_by_query[q] = parse_instamart_products(
                        payload, location_ref=loc_ref
                    )
                else:
                    results_by_query[q] = parse_zepto_products(
                        payload,
                        price_unit=self.zepto_mapping.price_unit,
                        location_ref=loc_ref,
                    )

        try:
            if (
                provider == "zepto"
                and hasattr(self.transport, "zepto_session_search")
                and isinstance(self.transport, StreamableHttpMcpTransport)
            ):
                loc_ref = destination.masked_label if destination else ""
                raw_map, eta_min = await self.transport.zepto_session_search(
                    access_token=access_token,
                    address_id=destination.address_id if destination else "",
                    queries=unique_queries,
                    allowed_tools=allowed,
                    discovered_tools=discovered,
                    search_tool=search_tool,
                    address_tool=self.zepto_mapping.address_tool,
                    timeout_s=timeout,
                )
                for q, payload in raw_map.items():
                    results_by_query[q] = parse_zepto_products(
                        payload,
                        price_unit=self.zepto_mapping.price_unit,
                        location_ref=loc_ref,
                        default_eta_minutes=eta_min,
                    )
            else:
                await asyncio.gather(*(_fetch_one(q) for q in unique_queries))
        except McpReadOnlyViolationError as exc:
            return ProviderSearchBatch(
                provider=provider,
                status="read_only_blocked",
                message=str(exc),
                discovered_tools=sorted(discovered.keys()),
            )
        except ProviderError as exc:
            return ProviderSearchBatch(
                provider=provider,
                status=exc.code,
                message=exc.message,
                retry_after_s=exc.retry_after_s,
                discovered_tools=sorted(discovered.keys()),
            )

        offers_by_item = {
            iid: list(results_by_query.get(q.strip(), [])) for iid, q in items
        }
        # Neither Instamart nor Zepto exposes a verified non-mutating cart fee quote tool;
        # we explicitly mark fees unknown rather than mutating a user cart or fabricating charges.
        fee_policy = ProviderFeePolicy(
            provider=provider,
            fees_known=False,
            unknown_charges=[
                f"{provider.title()} delivery, handling, small-basket, packaging, and surge fees require checkout preview and are not queried via read-only MCP."
            ],
        )
        return ProviderSearchBatch(
            provider=provider,
            status="ok",
            offers_by_item=offers_by_item,
            fee_policy=fee_policy,
            discovered_tools=sorted(discovered.keys()),
        )
