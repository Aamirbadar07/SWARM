"""Independent interoperability verification harness for SWARM UCP.

Proves real cross-implementation interoperability over HTTP against the upstream
Universal-Commerce-Protocol/samples Python Flower Shop server (pinned commit)
AND runs a standalone ucp-sdk client against a live SWARM 2026-08-25 business server.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.ucp_client import UcpPlatformClient
from backend.ucp_protocol import UCP_RELEASE_VERSION, UCP_SDK_VERSION
from backend.ucp_signing import SigningIdentity, sign_http_request
from merchants.ucp_server import create_ucp_merchant_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_http(url: str, timeout_s: float = 20.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            r = httpx.get(url, timeout=1.5)
            if r.status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.15)
    raise RuntimeError(f"Timeout waiting for {url}")


class _PlatformProfileHost:
    """Serves SWARM's platform profile (with both keys[] and 2026-04-08 signing_keys[])."""

    def __init__(self, port: int, identity: SigningIdentity, version: str):
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        self.app = FastAPI()
        self.identity = identity
        self.version = version

        @self.app.get("/.well-known/ucp")
        def _prof():
            client = UcpPlatformClient(
                platform_origin=self.url,
                identity=self.identity,
                platform_version=self.version,
            )
            doc = client.platform_profile()
            if self.version == "2026-04-08":
                doc["signing_keys"] = [self.identity.public_jwk]
            return JSONResponse(doc)

        @self.app.get("/health")
        def _h():
            return {"ok": True}

        self._srv = uvicorn.Server(
            uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="error")
        )
        self._th = threading.Thread(target=self._srv.run, daemon=True)

    def start(self) -> None:
        self._th.start()
        _wait_http(f"{self.url}/health")

    def stop(self) -> None:
        self._srv.should_exit = True
        self._th.join(timeout=3)


async def run_swarm_vs_samples(
    samples_dir: Path, upstream_python: Path
) -> dict[str, Any]:
    server_dir = samples_dir / "rest" / "python" / "server"
    data_dir = samples_dir / "rest" / "python" / "test_data" / "flower_shop"
    commit = (
        subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(samples_dir))
        .decode()
        .strip()
    )
    flower_port = _free_port()
    flower_url = f"http://127.0.0.1:{flower_port}"

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        prod_db = Path(td) / "products.db"
        tx_db = Path(td) / "transactions.db"
        subprocess.check_call(
            [
                str(upstream_python),
                str(server_dir / "import_csv.py"),
                f"--products_db_path={prod_db}",
                f"--transactions_db_path={tx_db}",
                f"--data_dir={data_dir}",
            ],
            cwd=str(server_dir),
            stdout=subprocess.DEVNULL,
        )

        proc = subprocess.Popen(
            [
                str(upstream_python),
                str(server_dir / "server.py"),
                f"--products_db_path={prod_db}",
                f"--transactions_db_path={tx_db}",
                f"--port={flower_port}",
                "--allow_insecure_profile_urls",
            ],
            cwd=str(server_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        ident = SigningIdentity()
        prof_0825 = _PlatformProfileHost(_free_port(), ident, UCP_RELEASE_VERSION)
        prof_0408 = _PlatformProfileHost(_free_port(), ident, "2026-04-08")
        prof_0825.start()
        prof_0408.start()
        try:
            _wait_http(f"{flower_url}/.well-known/ucp")
            results: dict[str, Any] = {
                "repo": "https://github.com/Universal-Commerce-Protocol/samples",
                "commit": commit,
                "server_url": flower_url,
                "checks": [],
            }

            # 1. Version mismatch proof: SWARM 2026-08-25 vs Flower Shop 2026-04-08
            c_0825 = UcpPlatformClient(
                platform_origin=prof_0825.url,
                identity=ident,
                platform_version=UCP_RELEASE_VERSION,
            )
            mismatch_outcome, _ = await c_0825.discover_merchant(
                merchant_key="FS",
                merchant_name="UCP Sample Flower Shop",
                origin=flower_url,
                allowed_origins={flower_url},
            )
            assert not mismatch_outcome.compatible
            assert mismatch_outcome.status == "version_mismatch"
            results["checks"].append(
                {
                    "name": "version_mismatch_detection_2026_08_25_vs_2026_04_08",
                    "passed": True,
                    "detail": mismatch_outcome.plain_summary,
                }
            )

            # 2. Matching published release (2026-04-08): discovery, negotiation, create, get, update, complete, cancel
            c_0408 = UcpPlatformClient(
                platform_origin=prof_0408.url,
                identity=ident,
                platform_version="2026-04-08",
            )
            ok_outcome, _ = await c_0408.discover_merchant(
                merchant_key="FS",
                merchant_name="UCP Sample Flower Shop",
                origin=flower_url,
                allowed_origins={flower_url},
                strict_release_validation=False,
            )
            assert ok_outcome.compatible, ok_outcome.model_dump()
            results["checks"].append(
                {
                    "name": "discover_and_negotiate_2026_04_08",
                    "passed": True,
                    "detail": f"Agreed capabilities={ok_outcome.agreed_capabilities}, extensions={ok_outcome.agreed_extensions}, handlers={ok_outcome.agreed_payment_handlers}",
                }
            )

            # Create checkout for bouquet_roses (Flower Shop's own catalog SKU!)
            st_c, created, _ = await c_0408.create_checkout(
                outcome=ok_outcome,
                payload={
                    "line_items": [{"item": {"id": "bouquet_roses"}, "quantity": 1}],
                    "buyer": {
                        "first_name": "Sandbox",
                        "last_name": "Buyer",
                        "email": "sandbox@swarm.local.test",
                    },
                    "payment": {"instruments": [], "handlers": []},
                    "fulfillment": {
                        "methods": [
                            {
                                "type": "shipping",
                                "destinations": [
                                    {
                                        "id": "dest_1",
                                        "type": "shipping_address",
                                        "street_address": "123 Market St",
                                        "address_locality": "San Francisco",
                                        "address_region": "CA",
                                        "postal_code": "94105",
                                        "address_country": "US",
                                    }
                                ],
                                "selected_destination_id": "dest_1",
                            }
                        ]
                    },
                },
                idempotency_key=str(uuid.uuid4()),
                allowed_origins={flower_url},
                validate_schema=False,
            )
            assert (
                st_c in (200, 201) and isinstance(created, dict) and created.get("id")
            ), (
                st_c,
                created,
            )
            cid = created["id"]
            results["checks"].append(
                {
                    "name": "create_checkout",
                    "passed": True,
                    "detail": f"HTTP {st_c}, id={cid}",
                }
            )

            # Retrieve (GET)
            st_g, got, _ = await c_0408.get_checkout(
                outcome=ok_outcome,
                checkout_id=cid,
                allowed_origins={flower_url},
                validate_schema=False,
            )
            assert st_g == 200 and isinstance(got, dict) and got["id"] == cid, (
                st_g,
                got,
            )
            results["checks"].append(
                {
                    "name": "get_checkout",
                    "passed": True,
                    "detail": f"HTTP 200, status={got['status']}",
                }
            )

            # Update (PUT): quantity 1 -> 2 and select first offered fulfillment option
            li0 = got["line_items"][0]
            methods = (got.get("fulfillment") or {}).get("methods") or []
            upd_ful = None
            if methods:
                m0 = methods[0]
                g0 = (m0.get("groups") or [{}])[0]
                opts = g0.get("options") or []
                sel_opt = opts[0]["id"] if opts else g0.get("selected_option_id")
                upd_ful = {
                    "methods": [
                        {
                            "id": m0["id"],
                            "type": m0["type"],
                            "line_item_ids": m0.get("line_item_ids") or [li0["id"]],
                            "destinations": m0.get("destinations") or [],
                            "selected_destination_id": m0.get(
                                "selected_destination_id"
                            ),
                            "groups": [
                                {
                                    "id": g0["id"],
                                    "line_item_ids": g0.get("line_item_ids")
                                    or [li0["id"]],
                                    "selected_option_id": sel_opt,
                                }
                            ],
                        }
                    ]
                }

            st_u, upd, _ = await c_0408.update_checkout(
                outcome=ok_outcome,
                checkout_id=cid,
                payload={
                    "id": cid,
                    "currency": got.get("currency", "USD"),
                    "line_items": [
                        {
                            "id": li0["id"],
                            "item": {"id": li0["item"]["id"]},
                            "quantity": 2,
                        }
                    ],
                    "buyer": got.get("buyer"),
                    "payment": got.get("payment")
                    or {"instruments": [], "handlers": []},
                    **({"fulfillment": upd_ful} if upd_ful else {}),
                },
                idempotency_key=str(uuid.uuid4()),
                allowed_origins={flower_url},
                validate_schema=False,
            )
            assert st_u == 200 and isinstance(upd, dict), (st_u, upd)
            assert upd["line_items"][0]["quantity"] == 2
            results["checks"].append(
                {
                    "name": "update_checkout",
                    "passed": True,
                    "detail": f"HTTP 200, qty updated 1->2, status={upd['status']}",
                }
            )

            # Complete (POST /complete) using Flower Shop's mock_payment_handler + success_token
            st_comp, comp, _ = await c_0408.complete_checkout(
                outcome=ok_outcome,
                checkout_id=cid,
                payload={
                    "payment": {
                        "instruments": [
                            {
                                "id": "instr_1",
                                "handler_id": "mock_payment_handler",
                                "type": "card",
                                "display": {"brand": "Visa", "last_digits": "1234"},
                                "credential": {
                                    "type": "token",
                                    "token": "success_token",
                                },
                                "billing_address": {
                                    "street_address": "123 Market St",
                                    "address_locality": "San Francisco",
                                    "address_region": "CA",
                                    "postal_code": "94105",
                                    "address_country": "US",
                                },
                            }
                        ]
                    },
                    "risk_signals": {},
                },
                idempotency_key=str(uuid.uuid4()),
                allowed_origins={flower_url},
                validate_schema=False,
            )
            assert (
                st_comp == 200
                and isinstance(comp, dict)
                and comp.get("status") == "completed"
            ), (
                st_comp,
                comp,
            )
            order_id = (comp.get("order") or {}).get("id")
            assert order_id
            results["checks"].append(
                {
                    "name": "complete_checkout",
                    "passed": True,
                    "detail": f"HTTP 200, status=completed, order_id={order_id}",
                }
            )

            # Separate checkout specifically for Cancellation (POST /cancel)
            st_c2, created2, _ = await c_0408.create_checkout(
                outcome=ok_outcome,
                payload={
                    "line_items": [{"item": {"id": "bouquet_roses"}, "quantity": 1}],
                    "payment": {"instruments": [], "handlers": []},
                },
                idempotency_key=str(uuid.uuid4()),
                allowed_origins={flower_url},
                validate_schema=False,
            )
            assert (
                st_c2 in (200, 201)
                and isinstance(created2, dict)
                and created2.get("id")
            )
            st_can, canceled, _ = await c_0408.cancel_checkout(
                outcome=ok_outcome,
                checkout_id=created2["id"],
                idempotency_key=str(uuid.uuid4()),
                allowed_origins={flower_url},
                validate_schema=False,
            )
            assert (
                st_can == 200
                and isinstance(canceled, dict)
                and canceled.get("status") == "canceled"
            ), (
                st_can,
                canceled,
            )
            results["checks"].append(
                {
                    "name": "separate_cancel_checkout",
                    "passed": True,
                    "detail": f"HTTP 200, id={created2['id']}, status=canceled",
                }
            )
            return results
        finally:
            prof_0825.stop()
            prof_0408.stop()
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
            time.sleep(0.2)


def run_independent_sdk_client_vs_swarm() -> dict[str, Any]:
    """Run a standalone client using official ucp-sdk==20260825.0.0 + httpx against live SWARM business."""
    from ucp_sdk.models.schemas import Checkout as SdkCheckout
    from ucp_sdk.models.schemas import ProfileBusinessSchema

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    m_app = create_ucp_merchant_app("A", public_base_url=base_url)
    srv = uvicorn.Server(
        uvicorn.Config(m_app, host="127.0.0.1", port=port, log_level="error")
    )
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    ident = SigningIdentity()
    prof_host = _PlatformProfileHost(_free_port(), ident, UCP_RELEASE_VERSION)
    prof_host.start()

    try:
        _wait_http(f"{base_url}/health")
        checks: list[dict[str, Any]] = []

        # 1. Discover & validate with official ucp-sdk 20260825.0.0 ProfileBusinessSchema
        prof_r = httpx.get(f"{base_url}/.well-known/ucp", timeout=5.0)
        assert prof_r.status_code == 200
        biz = ProfileBusinessSchema.model_validate(prof_r.json())
        endpoint = str(biz.ucp.services["dev.ucp.shopping"][0].endpoint).rstrip("/")
        checks.append(
            {
                "name": "sdk_discover_validate_2026_08_25",
                "passed": True,
                "detail": f"endpoint={endpoint}",
            }
        )

        def _req(method: str, path: str, body: dict | None = None) -> httpx.Response:
            url = endpoint + path
            hdrs = {
                "Accept": "application/json",
                "Request-Id": str(uuid.uuid4()),
                "Idempotency-Key": str(uuid.uuid4()),
                "UCP-Agent": f'profile="{prof_host.url}/.well-known/ucp"',
            }
            raw = b""
            if body is not None:
                raw = json.dumps(body, separators=(",", ":")).encode()
                hdrs["Content-Type"] = "application/json"
            hdrs.update(
                sign_http_request(ident, method=method, url=url, headers=hdrs, body=raw)
            )
            return httpx.request(
                method, url, content=raw or None, headers=hdrs, timeout=5.0
            )

        # 2. Create -> Get -> Update -> Complete + separate Cancel, validating EVERY response with ucp-sdk Checkout
        r1 = _req(
            "POST",
            "/checkout-sessions",
            {
                "line_items": [{"item": {"id": "A-S"}, "quantity": 2}],
                "buyer": {
                    "full_name": "Independent Client",
                    "email": "ind@example.test",
                },
                "fulfillment": {
                    "methods": [
                        {
                            "type": "shipping",
                            "destinations": [
                                {
                                    "id": "d1",
                                    "type": "shipping_address",
                                    "street_address": "1 Test Way",
                                    "address_locality": "Bengaluru",
                                    "address_region": "KA",
                                    "postal_code": "560001",
                                    "address_country": "IN",
                                }
                            ],
                            "selected_destination_id": "d1",
                        }
                    ]
                },
            },
        )
        assert r1.status_code == 201, r1.text
        c1 = SdkCheckout.model_validate(r1.json())
        checks.append(
            {
                "name": "sdk_create_checkout",
                "passed": True,
                "detail": f"id={c1.id}, status={c1.status}",
            }
        )

        r2 = _req("GET", f"/checkout-sessions/{c1.id}")
        assert r2.status_code == 200
        SdkCheckout.model_validate(r2.json())
        checks.append(
            {"name": "sdk_get_checkout", "passed": True, "detail": "HTTP 200 validated"}
        )

        r3 = _req(
            "PUT",
            f"/checkout-sessions/{c1.id}",
            {
                "line_items": [
                    {"id": c1.line_items[0].id, "item": {"id": "A-S"}, "quantity": 5}
                ],
                "buyer": {
                    "full_name": "Independent Client",
                    "email": "ind@example.test",
                },
                "fulfillment": {
                    "methods": [
                        {
                            "id": "method_shipping",
                            "type": "shipping",
                            "line_item_ids": [c1.line_items[0].id],
                            "destinations": [
                                {
                                    "id": "d1",
                                    "type": "shipping_address",
                                    "street_address": "1 Test Way",
                                    "address_locality": "Bengaluru",
                                    "address_region": "KA",
                                    "postal_code": "560001",
                                    "address_country": "IN",
                                }
                            ],
                            "selected_destination_id": "d1",
                            "groups": [
                                {
                                    "id": "group_all",
                                    "line_item_ids": [c1.line_items[0].id],
                                    "selected_option_id": "standard_local",
                                }
                            ],
                        }
                    ]
                },
            },
        )
        assert r3.status_code == 200
        c3 = SdkCheckout.model_validate(r3.json())
        assert c3.line_items[0].quantity == 5
        checks.append(
            {
                "name": "sdk_update_checkout",
                "passed": True,
                "detail": "qty 2->5 validated",
            }
        )

        r4 = _req(
            "POST",
            f"/checkout-sessions/{c1.id}/complete",
            {
                "payment": {
                    "instruments": [
                        {
                            "id": "instr_ind",
                            "handler_id": "mock_payment_handler",
                            "type": "card",
                            "credential": {"type": "token", "token": "success_token"},
                        }
                    ]
                }
            },
        )
        assert r4.status_code == 200
        c4 = SdkCheckout.model_validate(r4.json())
        assert c4.status == "completed" and c4.order and c4.order.id
        checks.append(
            {
                "name": "sdk_complete_checkout",
                "passed": True,
                "detail": f"order={c4.order.id}",
            }
        )

        r5 = _req(
            "POST",
            "/checkout-sessions",
            {"line_items": [{"item": {"id": "A-S"}, "quantity": 1}]},
        )
        c5 = SdkCheckout.model_validate(r5.json())
        r6 = _req("POST", f"/checkout-sessions/{c5.id}/cancel")
        assert r6.status_code == 200
        c6 = SdkCheckout.model_validate(r6.json())
        assert c6.status == "canceled"
        checks.append(
            {
                "name": "sdk_separate_cancel",
                "passed": True,
                "detail": f"id={c6.id} canceled",
            }
        )
        return {"ucp_sdk_version": UCP_SDK_VERSION, "checks": checks}
    finally:
        prof_host.stop()
        srv.should_exit = True
        th.join(timeout=3)
        m_app.state.ucp_state.conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples-dir", required=True)
    parser.add_argument("--upstream-python", required=True)
    args = parser.parse_args()

    s_res = asyncio.run(
        run_swarm_vs_samples(Path(args.samples_dir), Path(args.upstream_python))
    )
    i_res = run_independent_sdk_client_vs_swarm()
    print(
        json.dumps(
            {"swarm_vs_samples": s_res, "independent_sdk_vs_swarm": i_res}, indent=2
        )
    )
    print("UCP_INTEROP_ALL_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
