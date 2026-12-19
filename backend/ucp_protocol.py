"""Official UCP 2026-08-25 schema validation, discovery, and capability negotiation.

Uses:
- Pinned official JSON Schemas + REST OpenAPI from `shared/ucp_2026_08_25/`
- Official `ucp-sdk==20260825.0.0` Pydantic models
- Strict dependency pruning, version matching, payment handler intersection, and SSRF protection
"""

from __future__ import annotations

import email.utils
import json
import re
import ssl
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
from jsonschema import Draft202012Validator
from pydantic import BaseModel, Field
from referencing import Registry, Resource
from ucp_sdk.models.schemas import (
    Checkout as SdkCheckout,
)
from ucp_sdk.models.schemas import (
    ProfileBusinessSchema,
    ProfilePlatformSchema,
)

from backend.ucp_signing import SigningIdentity, UcpSecurityError, validate_ucp_url

UCP_RELEASE_VERSION = "2026-08-25"
UCP_SDK_VERSION = "20260825.0.0"

SHOPPING_SERVICE = "dev.ucp.shopping"
CAP_CHECKOUT = "dev.ucp.shopping.checkout"
CAP_FULFILLMENT = "dev.ucp.shopping.fulfillment"
MOCK_PAYMENT_HANDLER_NS = "dev.mock.payment_handler"
MOCK_PAYMENT_HANDLER_ID = "mock_payment_handler"

SPEC_OVERVIEW_URL = f"https://ucp.dev/{UCP_RELEASE_VERSION}/specification/overview/"
REST_OPENAPI_URL = (
    f"https://ucp.dev/{UCP_RELEASE_VERSION}/services/shopping/rest.openapi.json"
)
SPEC_CHECKOUT_URL = (
    f"https://ucp.dev/{UCP_RELEASE_VERSION}/specification/shopping/checkout/"
)
SCHEMA_CHECKOUT_URL = (
    f"https://ucp.dev/{UCP_RELEASE_VERSION}/schemas/shopping/checkout.json"
)
SPEC_FULFILLMENT_URL = (
    f"https://ucp.dev/{UCP_RELEASE_VERSION}/specification/fulfillment/"
)
SCHEMA_FULFILLMENT_URL = (
    f"https://ucp.dev/{UCP_RELEASE_VERSION}/schemas/shopping/fulfillment.json"
)

_REVERSE_DNS_RE = re.compile(r"^[a-z][a-z0-9]*(?:\.[a-z][a-z0-9_]*)+$")
_SCHEMAS_DIR = Path(__file__).resolve().parents[1] / "shared" / "ucp_2026_08_25"


@lru_cache(maxsize=1)
def _schema_registry() -> tuple[Registry, dict[str, dict[str, Any]]]:
    docs: dict[str, dict[str, Any]] = {}
    resources: list[tuple[str, Resource]] = []
    for path in sorted(_SCHEMAS_DIR.rglob("*.json")):
        if path.name == "MANIFEST.json":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        sid = data.get("$id")
        if isinstance(sid, str) and sid:
            docs[sid] = data
            resources.append((sid, Resource.from_contents(data)))
    return Registry().with_resources(resources), docs


@lru_cache(maxsize=1)
def pinned_openapi_2026_08_25() -> dict[str, Any]:
    path = _SCHEMAS_DIR / "services" / "shopping" / "rest.openapi.json"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def pinned_manifest_2026_08_25() -> dict[str, Any]:
    return json.loads((_SCHEMAS_DIR / "MANIFEST.json").read_text(encoding="utf-8"))


def validate_against_pinned_schema(
    payload: dict[str, Any],
    schema_id: str,
    *,
    sub_def: str | None = None,
) -> list[str]:
    """Validate a payload offline against the pinned 2026-08-25 Draft 2020-12 JSON Schema."""
    reg, docs = _schema_registry()
    doc = docs.get(schema_id)
    if doc is None:
        return [f"Pinned schema '{schema_id}' not found locally"]
    schema: dict[str, Any] = (
        {"$ref": f"{schema_id}#/$defs/{sub_def}"} if sub_def else doc
    )
    validator = Draft202012Validator(schema, registry=reg)
    errors = []
    for err in sorted(validator.iter_errors(payload), key=lambda e: list(e.path)):
        loc = ".".join(str(p) for p in err.absolute_path) or "$"
        errors.append(f"{loc}: {err.message}")
    return errors


def validate_business_profile_2026_08_25(profile: dict[str, Any]) -> list[str]:
    """Validate a business /.well-known/ucp profile using BOTH JSON Schema and ucp-sdk."""
    if not isinstance(profile, dict) or not isinstance(profile.get("ucp"), dict):
        return [
            "Discovery document must be a JSON object with a top-level 'ucp' object"
        ]
    errs = validate_against_pinned_schema(
        profile,
        f"https://ucp.dev/{UCP_RELEASE_VERSION}/schemas/profile.json",
        sub_def="business_schema",
    )
    try:
        ProfileBusinessSchema.model_validate(profile)
    except Exception as exc:  # noqa: BLE001
        errs.append(f"ucp-sdk ProfileBusinessSchema: {exc}")
    # Verify zero private JWK fields leaked in keys[]
    for idx, k in enumerate(profile.get("keys") or []):
        if isinstance(k, dict) and any(
            priv in k for priv in ("d", "p", "q", "dp", "dq", "qi", "oth", "k")
        ):
            errs.append(
                f"keys[{idx}]: private key material is forbidden in public profiles"
            )
    return errs


def validate_platform_profile_2026_08_25(profile: dict[str, Any]) -> list[str]:
    if not isinstance(profile, dict) or not isinstance(profile.get("ucp"), dict):
        return ["Platform profile must contain top-level 'ucp' object"]
    errs = validate_against_pinned_schema(
        profile,
        f"https://ucp.dev/{UCP_RELEASE_VERSION}/schemas/profile.json",
        sub_def="platform_schema",
    )
    try:
        ProfilePlatformSchema.model_validate(profile)
    except Exception as exc:  # noqa: BLE001
        errs.append(f"ucp-sdk ProfilePlatformSchema: {exc}")
    return errs


def validate_checkout_response_2026_08_25(
    payload: dict[str, Any], *, with_fulfillment: bool = False
) -> list[str]:
    """Validate a checkout response against base checkout, optional fulfillment extension, and ucp-sdk."""
    errs = validate_against_pinned_schema(
        payload,
        SCHEMA_CHECKOUT_URL,
    )
    if with_fulfillment and "fulfillment" in payload:
        errs.extend(
            validate_against_pinned_schema(
                payload,
                SCHEMA_FULFILLMENT_URL,
                sub_def="dev.ucp.shopping.checkout",
            )
        )
    try:
        SdkCheckout.model_validate(payload)
    except Exception as exc:  # noqa: BLE001
        errs.append(f"ucp-sdk Checkout: {exc}")
    return errs


def resolve_rest_operations_from_openapi(endpoint: str) -> dict[str, tuple[str, str]]:
    """Resolve checkout operation methods and concrete URLs from pinned 2026-08-25 OpenAPI."""
    spec = pinned_openapi_2026_08_25()
    base = endpoint.rstrip("/")
    ops: dict[str, tuple[str, str]] = {}
    for path_tpl, methods in (spec.get("paths") or {}).items():
        for http_method, op in methods.items():
            if not isinstance(op, dict):
                continue
            op_id = op.get("operationId")
            if op_id in (
                "create_checkout",
                "get_checkout",
                "update_checkout",
                "complete_checkout",
                "cancel_checkout",
            ):
                ops[op_id] = (http_method.upper(), base + path_tpl)
    return ops


def build_platform_profile(
    platform_origin: str,
    identity: SigningIdentity,
    *,
    version: str = UCP_RELEASE_VERSION,
    supported_capabilities: list[str] | None = None,
) -> dict[str, Any]:
    """Build SWARM's own UCP Platform Profile hosted at `/.well-known/ucp`."""
    caps_enabled = (
        supported_capabilities
        if supported_capabilities is not None
        else [CAP_CHECKOUT, CAP_FULFILLMENT]
    )
    capabilities: dict[str, list[dict[str, Any]]] = {}
    if CAP_CHECKOUT in caps_enabled:
        capabilities[CAP_CHECKOUT] = [
            {
                "version": version,
                "spec": f"https://ucp.dev/{version}/specification/shopping/checkout/"
                if version == UCP_RELEASE_VERSION
                else f"https://ucp.dev/{version}/specification/checkout/",
                "schema": f"https://ucp.dev/{version}/schemas/shopping/checkout.json",
            }
        ]
    if CAP_FULFILLMENT in caps_enabled:
        capabilities[CAP_FULFILLMENT] = [
            {
                "version": version,
                "spec": f"https://ucp.dev/{version}/specification/fulfillment/",
                "schema": f"https://ucp.dev/{version}/schemas/shopping/fulfillment.json",
                "extends": CAP_CHECKOUT,
            }
        ]

    base = platform_origin.rstrip("/")
    return {
        "ucp": {
            "version": version,
            "services": {
                SHOPPING_SERVICE: [
                    {
                        "version": version,
                        "spec": f"https://ucp.dev/{version}/specification/overview/",
                        "transport": "rest",
                        "schema": f"https://ucp.dev/{version}/services/shopping/rest.openapi.json",
                    }
                ]
            },
            "capabilities": capabilities,
            "payment_handlers": {
                MOCK_PAYMENT_HANDLER_NS: [
                    {
                        "id": MOCK_PAYMENT_HANDLER_ID,
                        "version": version,
                        "spec": f"{base}/api/ucp/specs/mock-payment-handler",
                        "schema": f"{base}/api/ucp/schemas/mock-payment-handler.json",
                        "config": {"environment": "sandbox_test_only"},
                    }
                ]
            },
        },
        "keys": [identity.public_jwk],
    }


class NegotiationExclusion(BaseModel):
    item: str
    category: (
        str  # version | binding | capability | extension | payment_handler | authority
    )
    reason: str


class NegotiationOutcome(BaseModel):
    compatible: bool
    merchant_key: str
    merchant_name: str
    origin: str
    status: str  # compatible | version_mismatch | incompatible_capability | incompatible_binding | incompatible_payment | offline | malformed | untrusted
    negotiated_version: str | None = None
    business_version: str | None = None
    platform_version: str = UCP_RELEASE_VERSION
    service_endpoint: str | None = None
    operations: dict[str, str] = Field(default_factory=dict)
    platform_capabilities: list[str] = Field(default_factory=list)
    business_capabilities: list[str] = Field(default_factory=list)
    agreed_capabilities: list[str] = Field(default_factory=list)
    agreed_extensions: list[str] = Field(default_factory=list)
    agreed_payment_handlers: list[str] = Field(default_factory=list)
    exclusions: list[NegotiationExclusion] = Field(default_factory=list)
    validation_errors: list[str] = Field(default_factory=list)
    plain_summary: str = ""
    cached: bool = False
    expires_at: float = 0.0
    fetched_at: float = 0.0
    profile: dict[str, Any] | None = None


def _extract_capability_map(ucp_obj: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    raw = ucp_obj.get("capabilities") or {}
    out: dict[str, list[dict[str, Any]]] = {}
    if isinstance(raw, dict):
        for name, val in raw.items():
            entries = val if isinstance(val, list) else [val]
            out[name] = [e for e in entries if isinstance(e, dict)]
    return out


def _extract_payment_handlers(
    ucp_obj: dict[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    raw = ucp_obj.get("payment_handlers") or {}
    out: dict[str, list[dict[str, Any]]] = {}
    if isinstance(raw, dict):
        for ns, val in raw.items():
            entries = val if isinstance(val, list) else [val]
            out[ns] = [e for e in entries if isinstance(e, dict)]
    return out


def negotiate_business_profile(
    *,
    merchant_key: str,
    merchant_name: str,
    origin: str,
    business_profile: dict[str, Any],
    platform_profile: dict[str, Any],
    allowed_origins: set[str] | None = None,
    allow_loopback_http: bool = True,
    strict_release_validation: bool = True,
) -> NegotiationOutcome:
    """Negotiate protocol version, REST service binding, capabilities, extensions, and payment handlers.

    Enforces:
    - Exact protocol version compatibility (supports business `supported_versions` mapping)
    - Reverse-domain capability naming & schema authority check
    - Recursive extension dependency pruning when a parent capability is missing/pruned
    - Mutually supported payment handler intersection (no silent fallback)
    """
    plat_ucp = platform_profile.get("ucp", {})
    plat_ver = str(plat_ucp.get("version", UCP_RELEASE_VERSION))
    plat_caps = _extract_capability_map(plat_ucp)
    plat_handlers = _extract_payment_handlers(plat_ucp)

    exclusions: list[NegotiationExclusion] = []
    if not isinstance(business_profile, dict) or not isinstance(
        business_profile.get("ucp"), dict
    ):
        return NegotiationOutcome(
            compatible=False,
            merchant_key=merchant_key,
            merchant_name=merchant_name,
            origin=origin,
            status="malformed",
            platform_version=plat_ver,
            platform_capabilities=sorted(plat_caps.keys()),
            validation_errors=["Profile missing top-level 'ucp' object"],
            plain_summary=f"{merchant_name} returned a malformed UCP profile and was excluded.",
            profile=business_profile if isinstance(business_profile, dict) else None,
        )

    biz_ucp = business_profile["ucp"]
    biz_ver = str(biz_ucp.get("version", ""))
    biz_caps = _extract_capability_map(biz_ucp)
    biz_handlers = _extract_payment_handlers(biz_ucp)

    # 1. Version negotiation (exact match or declared in supported_versions)
    supported_versions = biz_ucp.get("supported_versions") or {}
    version_ok = biz_ver == plat_ver or (
        isinstance(supported_versions, dict) and plat_ver in supported_versions
    )
    if not version_ok:
        exclusions.append(
            NegotiationExclusion(
                item=f"protocol:{biz_ver or 'missing'}",
                category="version",
                reason=(
                    f"{merchant_name} advertises UCP version '{biz_ver or 'unknown'}', "
                    f"which does not match SWARM's pinned version '{plat_ver}'."
                ),
            )
        )
        return NegotiationOutcome(
            compatible=False,
            merchant_key=merchant_key,
            merchant_name=merchant_name,
            origin=origin,
            status="version_mismatch",
            business_version=biz_ver,
            platform_version=plat_ver,
            platform_capabilities=sorted(plat_caps.keys()),
            business_capabilities=sorted(biz_caps.keys()),
            exclusions=exclusions,
            plain_summary=(
                f"{merchant_name} was excluded due to a UCP version mismatch "
                f"(business advertises {biz_ver or 'unknown'}, SWARM requires {plat_ver})."
            ),
            profile=business_profile,
        )

    # 2. Schema validation against pinned 2026-08-25 schema when targeting 2026-08-25
    val_errors: list[str] = []
    if strict_release_validation and plat_ver == UCP_RELEASE_VERSION:
        val_errors = validate_business_profile_2026_08_25(business_profile)
        if val_errors:
            return NegotiationOutcome(
                compatible=False,
                merchant_key=merchant_key,
                merchant_name=merchant_name,
                origin=origin,
                status="malformed",
                business_version=biz_ver,
                platform_version=plat_ver,
                platform_capabilities=sorted(plat_caps.keys()),
                business_capabilities=sorted(biz_caps.keys()),
                validation_errors=val_errors,
                plain_summary=(
                    f"{merchant_name} failed UCP {UCP_RELEASE_VERSION} profile schema validation "
                    f"({len(val_errors)} error(s)) and was excluded."
                ),
                profile=business_profile,
            )

    # 3. REST shopping service binding resolution & SSRF destination verification
    services = (biz_ucp.get("services") or {}).get(SHOPPING_SERVICE) or []
    svc_list = services if isinstance(services, list) else [services]
    rest_binding = next(
        (
            s
            for s in svc_list
            if isinstance(s, dict)
            and s.get("transport") == "rest"
            and s.get("endpoint")
        ),
        None,
    )
    if not rest_binding:
        exclusions.append(
            NegotiationExclusion(
                item=f"{SHOPPING_SERVICE}:rest",
                category="binding",
                reason=f"{merchant_name} does not advertise a REST endpoint for {SHOPPING_SERVICE}.",
            )
        )
        return NegotiationOutcome(
            compatible=False,
            merchant_key=merchant_key,
            merchant_name=merchant_name,
            origin=origin,
            status="incompatible_binding",
            business_version=biz_ver,
            platform_version=plat_ver,
            platform_capabilities=sorted(plat_caps.keys()),
            business_capabilities=sorted(biz_caps.keys()),
            exclusions=exclusions,
            plain_summary=(
                f"{merchant_name} does not advertise a REST shopping service binding and was excluded."
            ),
            profile=business_profile,
        )

    endpoint = str(rest_binding["endpoint"]).rstrip("/")
    try:
        validate_ucp_url(
            endpoint,
            allowed_origins=allowed_origins,
            allow_loopback_http=allow_loopback_http,
        )
    except UcpSecurityError as exc:
        exclusions.append(
            NegotiationExclusion(
                item=endpoint,
                category="authority",
                reason=f"Advertised endpoint blocked by security policy: {exc.message}",
            )
        )
        return NegotiationOutcome(
            compatible=False,
            merchant_key=merchant_key,
            merchant_name=merchant_name,
            origin=origin,
            status="untrusted",
            business_version=biz_ver,
            platform_version=plat_ver,
            platform_capabilities=sorted(plat_caps.keys()),
            business_capabilities=sorted(biz_caps.keys()),
            exclusions=exclusions,
            plain_summary=f"{merchant_name} advertised an unauthorized endpoint and was blocked.",
            profile=business_profile,
        )

    # 4. Capability intersection + reverse-domain authority check + recursive dependency pruning
    candidate_caps: dict[str, dict[str, Any]] = {}
    for cap_name, biz_entries in biz_caps.items():
        if not _REVERSE_DNS_RE.match(cap_name):
            exclusions.append(
                NegotiationExclusion(
                    item=cap_name,
                    category="authority",
                    reason=f"Capability '{cap_name}' violates reverse-domain naming.",
                )
            )
            continue
        if cap_name not in plat_caps:
            exclusions.append(
                NegotiationExclusion(
                    item=cap_name,
                    category="extension"
                    if any(e.get("extends") for e in biz_entries)
                    else "capability",
                    reason=f"SWARM platform does not declare support for '{cap_name}'; ignored.",
                )
            )
            continue
        # Match version compatibility on capability entries
        plat_vers = {e.get("version") for e in plat_caps[cap_name]}
        matched = next(
            (e for e in biz_entries if e.get("version") in plat_vers),
            None,
        )
        if not matched:
            exclusions.append(
                NegotiationExclusion(
                    item=cap_name,
                    category="capability",
                    reason=f"No matching version for capability '{cap_name}' (platform supports {sorted(v for v in plat_vers if v)}).",
                )
            )
            continue
        candidate_caps[cap_name] = matched

    # Also note platform capabilities the business omitted
    for plat_cap_name in plat_caps:
        if plat_cap_name not in biz_caps:
            is_req = plat_cap_name == CAP_CHECKOUT
            exclusions.append(
                NegotiationExclusion(
                    item=plat_cap_name,
                    category="capability" if is_req else "extension",
                    reason=(
                        f"{merchant_name} does not support required capability '{plat_cap_name}'."
                        if is_req
                        else f"{merchant_name} does not advertise optional extension '{plat_cap_name}'; disabled for this merchant."
                    ),
                )
            )

    # Recursive dependency pruning: any extension whose `extends` parent(s) are absent is pruned
    changed = True
    while changed:
        changed = False
        for cap_name in list(candidate_caps.keys()):
            entry = candidate_caps[cap_name]
            extends = entry.get("extends")
            if not extends:
                continue
            parents = [extends] if isinstance(extends, str) else list(extends)
            missing_parents = [p for p in parents if p not in candidate_caps]
            if missing_parents:
                del candidate_caps[cap_name]
                changed = True
                exclusions.append(
                    NegotiationExclusion(
                        item=cap_name,
                        category="extension",
                        reason=(
                            f"Extension '{cap_name}' pruned because parent capability "
                            f"{', '.join(missing_parents)} was not negotiated."
                        ),
                    )
                )

    if CAP_CHECKOUT not in candidate_caps:
        return NegotiationOutcome(
            compatible=False,
            merchant_key=merchant_key,
            merchant_name=merchant_name,
            origin=origin,
            status="incompatible_capability",
            negotiated_version=plat_ver,
            business_version=biz_ver,
            platform_version=plat_ver,
            service_endpoint=endpoint,
            platform_capabilities=sorted(plat_caps.keys()),
            business_capabilities=sorted(biz_caps.keys()),
            agreed_capabilities=sorted(candidate_caps.keys()),
            exclusions=exclusions,
            plain_summary=(
                f"{merchant_name} was excluded because required capability "
                f"'{CAP_CHECKOUT}' is missing or incompatible."
            ),
            profile=business_profile,
        )

    # 5. Payment handler compatibility intersection (match by namespace or handler id)
    agreed_handlers: list[str] = []
    plat_handler_ids = {
        h.get("id")
        for hs in plat_handlers.values()
        for h in hs
        if isinstance(h, dict) and h.get("id")
    }
    for ns, hs in biz_handlers.items():
        for h in hs:
            hid = h.get("id")
            if ns in plat_handlers or (hid and hid in plat_handler_ids):
                if hid and hid not in agreed_handlers:
                    agreed_handlers.append(str(hid))

    if not agreed_handlers:
        exclusions.append(
            NegotiationExclusion(
                item="payment_handlers",
                category="payment_handler",
                reason=(
                    f"{merchant_name} shares no compatible sandbox payment handler with SWARM "
                    f"(SWARM supports {sorted(plat_handler_ids)})."
                ),
            )
        )
        return NegotiationOutcome(
            compatible=False,
            merchant_key=merchant_key,
            merchant_name=merchant_name,
            origin=origin,
            status="incompatible_payment",
            negotiated_version=plat_ver,
            business_version=biz_ver,
            platform_version=plat_ver,
            service_endpoint=endpoint,
            platform_capabilities=sorted(plat_caps.keys()),
            business_capabilities=sorted(biz_caps.keys()),
            agreed_capabilities=sorted(candidate_caps.keys()),
            exclusions=exclusions,
            plain_summary=(
                f"{merchant_name} has no compatible test payment handler and was excluded."
            ),
            profile=business_profile,
        )

    agreed_exts = sorted(
        k for k, v in candidate_caps.items() if v.get("extends") is not None
    )
    agreed_roots = sorted(
        k for k, v in candidate_caps.items() if v.get("extends") is None
    )
    ops_raw = resolve_rest_operations_from_openapi(endpoint)
    ops_display = {k: f"{m} {u}" for k, (m, u) in ops_raw.items()}

    if CAP_FULFILLMENT in agreed_exts:
        summary = (
            f"{merchant_name} negotiated UCP {plat_ver} over REST with checkout, "
            f"fulfillment extension, and sandbox payment handler ({', '.join(agreed_handlers)})."
        )
    else:
        summary = (
            f"{merchant_name} negotiated UCP {plat_ver} checkout over REST without the optional "
            f"fulfillment extension (disabled cleanly; delivery options limited to base checkout)."
        )

    return NegotiationOutcome(
        compatible=True,
        merchant_key=merchant_key,
        merchant_name=merchant_name,
        origin=origin,
        status="compatible",
        negotiated_version=plat_ver,
        business_version=biz_ver,
        platform_version=plat_ver,
        service_endpoint=endpoint,
        operations=ops_display,
        platform_capabilities=sorted(plat_caps.keys()),
        business_capabilities=sorted(biz_caps.keys()),
        agreed_capabilities=agreed_roots,
        agreed_extensions=agreed_exts,
        agreed_payment_handlers=agreed_handlers,
        exclusions=exclusions,
        plain_summary=summary,
        profile=business_profile,
    )


def _parse_cache_ttl(headers: httpx.Headers, default_ttl: int = 300) -> int:
    cc = headers.get("cache-control", "").lower()
    if "no-store" in cc or "no-cache" in cc:
        return 0
    m = re.search(r"max-age\s*=\s*(\d+)", cc)
    if m:
        return max(0, min(int(m.group(1)), 3600))
    exp_hdr = headers.get("expires")
    if exp_hdr:
        try:
            dt = email.utils.parsedate_to_datetime(exp_hdr)
            return max(0, min(int(dt.timestamp() - time.time()), 3600))
        except (TypeError, ValueError):
            pass
    return default_ttl


class ProfileCache:
    """In-memory HTTP discovery profile cache honoring Cache-Control/Expires TTL."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[float, float, dict[str, Any]]] = {}

    def get(self, url: str) -> tuple[dict[str, Any], float, float] | None:
        entry = self._entries.get(url)
        if not entry:
            return None
        fetched_at, expires_at, doc = entry
        if time.time() >= expires_at:
            self._entries.pop(url, None)
            return None
        return doc, fetched_at, expires_at

    def put(self, url: str, doc: dict[str, Any], ttl_s: int) -> tuple[float, float]:
        now = time.time()
        exp = now + max(0, ttl_s)
        if ttl_s > 0:
            self._entries[url] = (now, exp, doc)
        return now, exp

    def clear(self) -> None:
        self._entries.clear()


async def fetch_ucp_profile(
    origin_or_url: str,
    *,
    allowed_origins: set[str] | None,
    cache: ProfileCache | None = None,
    ca_bundle: str | bool = True,
    allow_loopback_http: bool = True,
    timeout_s: float = 5.0,
    headers: dict[str, str] | None = None,
    force_refresh: bool = False,
) -> tuple[dict[str, Any], bool, float, float, int, float]:
    """Fetch and cache a UCP discovery profile over HTTP(S) without following arbitrary redirects."""
    url = (
        origin_or_url
        if "/.well-known/ucp" in origin_or_url or origin_or_url.endswith(".json")
        else origin_or_url.rstrip("/") + "/.well-known/ucp"
    )
    validate_ucp_url(
        url,
        allowed_origins=allowed_origins,
        allow_loopback_http=allow_loopback_http,
    )
    if cache and not force_refresh:
        hit = cache.get(url)
        if hit is not None:
            doc, fetched_at, expires_at = hit
            return doc, True, fetched_at, expires_at, 200, 0.0

    t0 = time.perf_counter()
    verify_opt: ssl.SSLContext | bool = (
        ssl.create_default_context(cafile=ca_bundle)
        if isinstance(ca_bundle, str)
        else ca_bundle
    )
    async with httpx.AsyncClient(
        verify=verify_opt,
        follow_redirects=False,
        timeout=timeout_s,
    ) as client:
        resp = await client.get(
            url, headers={"Accept": "application/json", **(headers or {})}
        )
    dur_ms = round((time.perf_counter() - t0) * 1000, 1)
    if 300 <= resp.status_code < 400:
        raise UcpSecurityError(
            "unexpected_redirect",
            resp.status_code,
            f"Blocked HTTP {resp.status_code} redirect while fetching UCP profile",
        )
    if resp.status_code != 200:
        raise UcpSecurityError(
            "profile_http_error",
            resp.status_code,
            f"Discovery endpoint returned HTTP {resp.status_code}",
        )
    try:
        doc = resp.json()
    except ValueError as exc:
        raise UcpSecurityError(
            "malformed_json", 502, f"Discovery profile is not valid JSON: {exc}"
        ) from exc
    if not isinstance(doc, dict):
        raise UcpSecurityError(
            "malformed_json", 502, "Discovery profile root must be a JSON object"
        )
    ttl = _parse_cache_ttl(resp.headers)
    if cache:
        fetched_at, expires_at = cache.put(url, doc, ttl)
    else:
        fetched_at = time.time()
        expires_at = fetched_at + ttl
    return doc, False, fetched_at, expires_at, resp.status_code, dur_ms
