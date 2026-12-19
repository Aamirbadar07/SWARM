"""Standards-based cryptographic signing, SSRF URL guards, local TLS, and trace redaction for UCP 2026-08-25.

Implements:
- ECDSA P-256 (ES256) keypair management with RFC 7638 SHA-256 JWK thumbprint `kid`
- RFC 9530 `Content-Digest` (`sha-256=:<base64>:`)
- RFC 9421 HTTP Message Signatures (`Signature` + `Signature-Input`) with raw fixed-width r||s ES256 bytes
- RFC 8941 `UCP-Agent` Dictionary parsing (`profile="<uri>"`)
- Strict SSRF & authorized-origin URL validation (blocks metadata IPs, private CIDRs, arbitrary redirects)
- Local test CA + localhost TLS certificate generation via `cryptography.x509` (no verify=False)
- Server-side trace redaction before persistence or inspector rendering
"""

from __future__ import annotations

import base64
import copy
import datetime
import hashlib
import ipaddress
import json
import os
import re
import socket
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_UCP_AGENT_RE = re.compile(r'profile\s*=\s*"([^"]+)"')
_SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "x-serverless-authorization",
        "x-swarm-session-scope",
        "cookie",
        "set-cookie",
        "x-api-key",
        "signature",
        "signature-input",
        "simulation-secret",
        "token",
        "access_token",
        "refresh_token",
        "credential",
        "credentials",
        "private_key",
        "secret",
        "password",
        "d",
        "email",
        "phone",
        "phone_number",
        "street_address",
        "billing_address",
        "card_number",
        "pan",
        "cvv",
        "last_digits",
    }
)


class UcpSecurityError(ValueError):
    """Raised when URL validation, signature verification, or header checks fail."""

    def __init__(self, code: str, status_code: int, message: str):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.message = message


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(val: str) -> bytes:
    return base64.urlsafe_b64decode(val + "=" * (-len(val) % 4))


def jwk_thumbprint(jwk: dict[str, Any]) -> str:
    """RFC 7638 SHA-256 thumbprint for an EC P-256 public JWK."""
    canonical = json.dumps(
        {
            "crv": jwk["crv"],
            "kty": jwk["kty"],
            "x": jwk["x"],
            "y": jwk["y"],
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return _b64u_encode(hashlib.sha256(canonical.encode("utf-8")).digest())


class SigningIdentity:
    """Holds an ES256 P-256 keypair and publishes ONLY public JWK metadata for profile `keys[]`."""

    def __init__(self, private_key: ec.EllipticCurvePrivateKey | None = None):
        self._private = private_key or ec.generate_private_key(ec.SECP256R1())
        pub = self._private.public_key().public_numbers()
        x = _b64u_encode(pub.x.to_bytes(32, "big"))
        y = _b64u_encode(pub.y.to_bytes(32, "big"))
        base_jwk = {"kty": "EC", "crv": "P-256", "x": x, "y": y}
        self.kid = jwk_thumbprint(base_jwk)
        self.public_jwk: dict[str, Any] = {
            "kid": self.kid,
            "kty": "EC",
            "crv": "P-256",
            "x": x,
            "y": y,
            "alg": "ES256",
            "use": "sig",
        }

    def sign_raw_es256(self, data: bytes) -> bytes:
        """Sign data using ECDSA P-256 and emit RFC 9421 64-byte raw r||s bytes."""
        der = self._private.sign(data, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")

    @classmethod
    def from_pem(cls, pem_text: str) -> SigningIdentity:
        """Load a stable ES256 P-256 signing identity from a PEM private key string."""
        normalized = pem_text.strip().replace("\\n", "\n")
        if not normalized:
            raise ValueError("Empty PEM signing key")
        key = serialization.load_pem_private_key(
            normalized.encode("utf-8"), password=None
        )
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(
            key.curve, ec.SECP256R1
        ):
            raise ValueError("UCP signing key must be an ECDSA P-256 (SECP256R1) key")
        return cls(private_key=key)

    @classmethod
    def from_env(
        cls, env_var: str = "SWARM_UCP_SIGNING_KEY_PEM", *, required: bool = False
    ) -> SigningIdentity:
        """Load a Secret Manager-backed identity from env, or generate ephemerally for local dev."""
        raw = os.getenv(env_var, "").strip()
        if raw:
            return cls.from_pem(raw)
        if required:
            raise RuntimeError(f"Missing required signing key secret in {env_var}")
        return cls()


def verify_raw_es256(jwk: dict[str, Any], data: bytes, sig: bytes) -> bool:
    """Verify a raw 64-byte r||s ES256 signature against a public EC P-256 JWK."""
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256" or len(sig) != 64:
        return False
    try:
        x = int.from_bytes(_b64u_decode(jwk["x"]), "big")
        y = int.from_bytes(_b64u_decode(jwk["y"]), "big")
        pub = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
        r = int.from_bytes(sig[:32], "big")
        s = int.from_bytes(sig[32:], "big")
        pub.verify(encode_dss_signature(r, s), data, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, KeyError, ValueError, TypeError):
        return False


def compute_content_digest(body: bytes) -> str:
    """RFC 9530 sha-256 Content-Digest over raw wire bytes."""
    return (
        f"sha-256=:{base64.b64encode(hashlib.sha256(body).digest()).decode('ascii')}:"
    )


def verify_content_digest(header_value: str | None, body: bytes) -> bool:
    if not header_value:
        return False
    expected = hashlib.sha256(body).digest()
    for part in header_value.split(","):
        k, _, v = part.partition("=")
        if k.strip().lower() != "sha-256":
            continue
        v = v.strip()
        if v.startswith(":") and v.endswith(":"):
            try:
                return base64.b64decode(v[1:-1], validate=True) == expected
            except ValueError:
                return False
    return False


def _build_signature_base(
    components: list[str],
    sig_params: str,
    *,
    method: str,
    authority: str,
    path: str,
    query: str,
    headers_lc: dict[str, str],
) -> bytes | None:
    lines: list[str] = []
    for comp in components:
        if comp == "@method":
            val: str | None = method.upper()
        elif comp == "@authority":
            val = authority.lower()
        elif comp == "@path":
            val = path or "/"
        elif comp == "@query":
            val = f"?{query}" if query else "?"
        elif comp == "@status":
            val = headers_lc.get("@status")
        else:
            val = headers_lc.get(comp.lower())
        if val is None:
            return None
        lines.append(f'"{comp}": {val}')
    lines.append(f'"@signature-params": {sig_params}')
    return "\n".join(lines).encode("utf-8")


def sign_http_request(
    identity: SigningIdentity,
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes,
    created: int | None = None,
) -> dict[str, str]:
    """Return RFC 9530 Content-Digest + RFC 9421 Signature-Input & Signature headers."""
    parts = urlsplit(url)
    authority = parts.netloc
    path = parts.path or "/"
    query = parts.query
    out: dict[str, str] = {}
    headers_lc = {k.lower(): v for k, v in headers.items()}

    components = ["@method", "@authority", "@path"]
    if query:
        components.append("@query")
    if body:
        digest = compute_content_digest(body)
        out["Content-Digest"] = digest
        headers_lc["content-digest"] = digest
        components.append("content-digest")
        if "content-type" in headers_lc:
            components.append("content-type")
    if "idempotency-key" in headers_lc:
        components.append("idempotency-key")
    if "ucp-agent" in headers_lc:
        components.append("ucp-agent")
    if "x-swarm-session-scope" in headers_lc:
        components.append("x-swarm-session-scope")

    ts = int(time.time()) if created is None else created
    inner = " ".join(f'"{c}"' for c in components)
    sig_params = f'({inner});created={ts};keyid="{identity.kid}";alg="es256"'
    base = _build_signature_base(
        components,
        sig_params,
        method=method,
        authority=authority,
        path=path,
        query=query,
        headers_lc=headers_lc,
    )
    assert base is not None
    sig_b64 = base64.b64encode(identity.sign_raw_es256(base)).decode("ascii")
    out["Signature-Input"] = f"sig1={sig_params}"
    out["Signature"] = f"sig1=:{sig_b64}:"
    return out


def sign_http_response(
    identity: SigningIdentity,
    *,
    status_code: int,
    body: bytes,
    content_type: str = "application/json",
    created: int | None = None,
) -> dict[str, str]:
    """Sign an HTTP response body with Content-Digest + RFC 9421 Signature headers."""
    digest = compute_content_digest(body)
    ts = int(time.time()) if created is None else created
    components = ["@status", "content-digest", "content-type"]
    inner = " ".join(f'"{c}"' for c in components)
    sig_params = f'({inner});created={ts};keyid="{identity.kid}";alg="es256"'
    base = _build_signature_base(
        components,
        sig_params,
        method="",
        authority="",
        path="",
        query="",
        headers_lc={
            "@status": str(status_code),
            "content-digest": digest,
            "content-type": content_type,
        },
    )
    assert base is not None
    sig_b64 = base64.b64encode(identity.sign_raw_es256(base)).decode("ascii")
    return {
        "Content-Digest": digest,
        "Signature-Input": f"sig1={sig_params}",
        "Signature": f"sig1=:{sig_b64}:",
    }


def _parse_sig_input(val: str) -> tuple[str, list[str], str, dict[str, str]] | None:
    label, eq, rest = val.strip().partition("=")
    if not eq or not label or not rest.startswith("("):
        return None
    end = rest.find(")")
    if end < 0:
        return None
    comps = [c.strip().strip('"') for c in rest[1:end].split() if c.strip()]
    params: dict[str, str] = {}
    for seg in rest[end + 1 :].split(";"):
        seg = seg.strip()
        if not seg:
            continue
        k, _, v = seg.partition("=")
        params[k.strip()] = v.strip().strip('"')
    return label.strip(), comps, rest.strip(), params


def _parse_sig_bytes(val: str, target_label: str) -> bytes | None:
    for member in val.split(","):
        label, eq, raw = member.strip().partition("=")
        if not eq or label.strip() != target_label:
            continue
        raw = raw.strip()
        if raw.startswith(":") and raw.endswith(":"):
            try:
                return base64.b64decode(raw[1:-1], validate=True)
            except ValueError:
                return None
    return None


def verify_http_request_signature(
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes,
    jwks: list[dict[str, Any]],
    max_skew_seconds: int = 300,
) -> tuple[bool, str]:
    """Verify RFC 9530 Content-Digest and RFC 9421 ES256 Signature against published JWKs."""
    headers_lc = {k.lower(): v for k, v in headers.items()}
    sig_input = headers_lc.get("signature-input")
    sig_hdr = headers_lc.get("signature")
    if not sig_input or not sig_hdr:
        return False, "Missing Signature or Signature-Input header"

    if body and "content-digest" in headers_lc:
        if not verify_content_digest(headers_lc.get("content-digest"), body):
            return False, "Content-Digest does not match request body"

    parsed = _parse_sig_input(sig_input)
    if not parsed:
        return False, "Malformed Signature-Input header"
    label, comps, raw_params, params = parsed

    # Ensure mandatory components are covered
    for req in ("@method", "@authority", "@path"):
        if req not in comps:
            return False, f"Signature missing required component {req}"
    if body and "content-digest" not in comps:
        return False, "Signature on body request must cover content-digest"

    created_raw = params.get("created")
    if created_raw:
        try:
            created = int(created_raw)
        except ValueError:
            return False, "Invalid Signature-Input created timestamp"
        if abs(time.time() - created) > max_skew_seconds:
            return False, "Signature timestamp outside allowed skew window"

    kid = params.get("keyid")
    if not kid:
        return False, "Signature-Input missing keyid"
    jwk = next((k for k in jwks if k.get("kid") == kid), None)
    if not jwk:
        return False, f"Unknown signing keyid '{kid}'"

    sig_bytes = _parse_sig_bytes(sig_hdr, label)
    if sig_bytes is None:
        return False, "Malformed Signature header bytes"

    parts = urlsplit(url)
    base = _build_signature_base(
        comps,
        raw_params,
        method=method,
        authority=parts.netloc,
        path=parts.path or "/",
        query=parts.query,
        headers_lc=headers_lc,
    )
    if base is None:
        return False, "Could not resolve covered signature components"
    if not verify_raw_es256(jwk, base, sig_bytes):
        return False, "Cryptographic ES256 signature verification failed"
    return True, f"Verified ES256 signature (kid={kid[:12]}...)"


def verify_http_response_signature(
    *,
    status_code: int,
    headers: dict[str, str],
    body: bytes,
    jwks: list[dict[str, Any]],
) -> tuple[bool, str]:
    """Verify a signed HTTP response when Signature headers are returned."""
    headers_lc = {k.lower(): v for k, v in headers.items()}
    sig_input = headers_lc.get("signature-input")
    sig_hdr = headers_lc.get("signature")
    if not sig_input or not sig_hdr:
        return False, "Unsigned response"
    if body and not verify_content_digest(headers_lc.get("content-digest"), body):
        return False, "Response Content-Digest mismatch"
    parsed = _parse_sig_input(sig_input)
    if not parsed:
        return False, "Malformed response Signature-Input"
    label, comps, raw_params, params = parsed
    kid = params.get("keyid", "")
    jwk = next((k for k in jwks if k.get("kid") == kid), None)
    if not jwk:
        return False, f"Response keyid '{kid}' not published in business keys[]"
    sig_bytes = _parse_sig_bytes(sig_hdr, label)
    if sig_bytes is None:
        return False, "Malformed response Signature bytes"
    headers_lc["@status"] = str(status_code)
    base = _build_signature_base(
        comps,
        raw_params,
        method="",
        authority="",
        path="",
        query="",
        headers_lc=headers_lc,
    )
    if base is None or not verify_raw_es256(jwk, base, sig_bytes):
        return False, "Response ES256 signature verification failed"
    return True, f"Verified response ES256 signature (kid={kid[:12]}...)"


def parse_ucp_agent_profile_url(header_value: str | None) -> str | None:
    """Extract the profile URI from an RFC 8941 `UCP-Agent` Dictionary header."""
    if not header_value:
        return None
    m = _UCP_AGENT_RE.search(header_value)
    return m.group(1).strip() if m else None


def origin_of(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme.lower()}://{p.netloc.lower()}"


def validate_ucp_url(
    url: str,
    *,
    allowed_origins: set[str] | None = None,
    allow_loopback_http: bool = True,
) -> str:
    """Restrict UCP profile/service/key URLs to authorized destinations and block SSRF.

    - Blocks non-HTTP(S) schemes, credentials in URL, cloud metadata IPs (169.254.169.254),
      and non-loopback private/link-local/reserved addresses.
    - When `allowed_origins` is provided, requires exact scheme://host[:port] match.
    - Requires HTTPS unless host is localhost / 127.0.0.1 and `allow_loopback_http` is True.
    """
    if not isinstance(url, str) or not url.strip():
        raise UcpSecurityError("invalid_url", 400, "Empty UCP URL")
    p = urlsplit(url.strip())
    scheme = p.scheme.lower()
    if scheme not in ("http", "https"):
        raise UcpSecurityError(
            "invalid_url", 400, f"Unsupported UCP URL scheme '{scheme}'"
        )
    if p.username or p.password:
        raise UcpSecurityError(
            "invalid_url", 400, "Credentials are forbidden in UCP URLs"
        )
    host = (p.hostname or "").lower()
    if not host:
        raise UcpSecurityError("invalid_url", 400, "Missing host in UCP URL")

    is_loopback_host = host in ("localhost", "127.0.0.1")
    if scheme == "http" and not (allow_loopback_http and is_loopback_host):
        raise UcpSecurityError(
            "insecure_url",
            400,
            f"Plain HTTP is forbidden for non-loopback origin '{host}'",
        )

    # Check explicit IP or resolved IP against cloud metadata / private networks
    try:
        ip_objs = [ipaddress.ip_address(host)]
    except ValueError:
        ip_objs = []
        if not is_loopback_host:
            try:
                infos = socket.getaddrinfo(
                    host, p.port or (443 if scheme == "https" else 80)
                )
                ip_objs = [ipaddress.ip_address(info[4][0]) for info in infos]
            except OSError:
                ip_objs = []

    norm_origin = f"{scheme}://{p.netloc.lower()}"
    norm_allowed = (
        {origin_of(o) for o in allowed_origins if o}
        if allowed_origins is not None
        else None
    )
    explicitly_allowed_loopback = (
        norm_allowed is not None and norm_origin in norm_allowed
    )

    for ip in ip_objs:
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
            raise UcpSecurityError(
                "ssrf_blocked", 400, f"Blocked restricted IP destination '{ip}'"
            )
        if ip.is_private and not (
            ip.is_loopback and (allow_loopback_http or explicitly_allowed_loopback)
        ):
            raise UcpSecurityError(
                "ssrf_blocked", 400, f"Blocked private network IP destination '{ip}'"
            )

    if norm_allowed is not None and norm_origin not in norm_allowed:
        raise UcpSecurityError(
            "untrusted_origin",
            400,
            f"Origin '{norm_origin}' is not in the authorized UCP destination allowlist",
        )
    return url.strip()


def validate_deployed_https_origin(url: str, *, label: str) -> str:
    """Validate a canonical deployed HTTPS origin (no path, query, credentials, IP literal, or loopback)."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError(f"{label} is required in deployed UCP mode")
    p = urlsplit(raw)
    if p.scheme.lower() != "https":
        raise ValueError(f"{label} must use https:// in deployed UCP mode")
    if p.username or p.password:
        raise ValueError(f"{label} must not contain credentials")
    if p.path not in ("", "/") or p.query or p.fragment:
        raise ValueError(
            f"{label} must be an origin only (no path, query, or fragment)"
        )
    host = (p.hostname or "").lower()
    if not host or host in ("localhost", "127.0.0.1", "::1"):
        raise ValueError(f"{label} must not be empty or loopback in deployed UCP mode")
    try:
        ipaddress.ip_address(host)
        raise ValueError(
            f"{label} must be a hostname, not an IP literal in deployed UCP mode"
        )
    except ValueError as exc:
        if "must be a hostname" in str(exc):
            raise
    norm = f"https://{p.netloc.lower()}"
    validate_ucp_url(norm, allowed_origins=None, allow_loopback_http=False)
    return norm


def ensure_local_tls_certs(cert_dir: Path) -> tuple[Path, Path, Path]:
    """Generate a local test CA and localhost/127.0.0.1 server certificate (never disables verification)."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    ca_cert_path = cert_dir / "swarm-local-ca.pem"
    srv_cert_path = cert_dir / "swarm-local-server.pem"
    srv_key_path = cert_dir / "swarm-local-server.key"
    if ca_cert_path.exists() and srv_cert_path.exists() and srv_key_path.exists():
        return ca_cert_path, srv_cert_path, srv_key_path

    now = datetime.datetime.now(datetime.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "SWARM Local UCP Test CA")]
    )
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(ca_ski, critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    srv_key = ec.generate_private_key(ec.SECP256R1())
    srv_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    san = x509.SubjectAlternativeName(
        [
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
        ]
    )
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(srv_name)
        .issuer_name(ca_name)
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(san, critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_cert_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    srv_cert_path.write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    srv_key_path.write_bytes(
        srv_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ca_cert_path, srv_cert_path, srv_key_path


def redact_trace_payload(value: Any) -> Any:
    """Recursively redact secrets, tokens, signatures, private keys, and PII before persistence."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            kl = str(k).lower()
            if kl in _SENSITIVE_KEYS or any(
                s in kl
                for s in ("secret", "password", "token", "private_key", "cookie")
            ):
                out[k] = "[REDACTED]"
            else:
                out[k] = redact_trace_payload(v)
        return out
    if isinstance(value, list):
        return [redact_trace_payload(item) for item in value]
    if isinstance(value, str) and len(value) > 4000:
        return value[:4000] + "...[truncated]"
    return copy.deepcopy(value)
