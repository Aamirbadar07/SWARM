"""One-command local UCP 2026-08-25 multi-merchant demo launcher for Windows/Linux/macOS.

Starts three independently addressable UCP business servers:
  - Garden Kitchen (A) on 127.0.0.1:8801
  - Citrus Market  (B) on 127.0.0.1:8802
  - Cocoa Corner   (C) on 127.0.0.1:8803
and SWARM platform on 127.0.0.1:8765 with SWARM_UCP_ENABLED=1 & SWARM_UCP_INSPECTOR=1.
Supports --tls to generate a local test CA + HTTPS certs without disabling TLS validation.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.ucp_signing import ensure_local_tls_certs


def _wait_ready(
    url: str, *, verify: str | bool = True, timeout_s: float = 20.0
) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            r = httpx.get(url, verify=verify, timeout=1.5)
            if r.status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise RuntimeError(f"Service did not become ready at {url}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Launch SWARM + 3 UCP 2026-08-25 sandbox merchants."
    )
    parser.add_argument(
        "--tls", action="store_true", help="Serve merchants over local CA HTTPS."
    )
    parser.add_argument("--port", type=int, default=8765, help="SWARM platform port.")
    parser.add_argument("--merchant-base-port", type=int, default=8801)
    parser.add_argument(
        "--live-compare", action="store_true", help="Also enable SWARM_LIVE_COMPARE=1."
    )
    args = parser.parse_args()

    py = sys.executable
    scheme = "https" if args.tls else "http"
    cert_dir = REPO / ".runtime" / "ucp-tls"
    ca_verify: str | bool = True
    if args.tls:
        ca_path, _, _ = ensure_local_tls_certs(cert_dir)
        ca_verify = str(ca_path)

    merchants = {
        "A": args.merchant_base_port,
        "B": args.merchant_base_port + 1,
        "C": args.merchant_base_port + 2,
    }
    merchant_urls = {k: f"{scheme}://127.0.0.1:{p}" for k, p in merchants.items()}
    procs: list[subprocess.Popen] = []

    def _shutdown(*_a):
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        db_dir = REPO / ".runtime" / "ucp-demo-dbs"
        db_dir.mkdir(parents=True, exist_ok=True)
        for k, port in merchants.items():
            cmd = [
                py,
                "-m",
                "merchants.ucp_server",
                "--merchant",
                k,
                "--port",
                str(port),
                "--db",
                str(db_dir / f"merchant_{k}.db"),
            ]
            if args.tls:
                cmd.extend(["--tls", "--cert-dir", str(cert_dir)])
            procs.append(subprocess.Popen(cmd, cwd=str(REPO)))

        for k, url in merchant_urls.items():
            _wait_ready(f"{url}/health", verify=ca_verify)
            print(f"  [OK] UCP Merchant {k}: {url}/.well-known/ucp", flush=True)

        env = os.environ.copy()
        env.update(
            {
                "SWARM_MODE": env.get("SWARM_MODE", "local"),
                "SWARM_DEPLOYED": "0",
                "PORT": str(args.port),
                "SWARM_UCP_ENABLED": "1",
                "SWARM_UCP_INSPECTOR": "1",
                "SWARM_UCP_MERCHANTS": json.dumps(merchant_urls),
                "SWARM_UCP_PLATFORM_ORIGIN": f"http://127.0.0.1:{args.port}",
                "SWARM_LIVE_COMPARE": "1"
                if args.live_compare
                else env.get("SWARM_LIVE_COMPARE", "0"),
            }
        )
        if args.tls:
            env["SWARM_UCP_CA_BUNDLE"] = str(ca_verify)

        procs.append(subprocess.Popen([py, "start.py"], cwd=str(REPO), env=env))
        _wait_ready(f"http://127.0.0.1:{args.port}/api/health")
        print(
            f"\nSWARM UCP Sandbox Demo ready at http://127.0.0.1:{args.port}",
            flush=True,
        )
        print(
            f"  Platform profile: http://127.0.0.1:{args.port}/.well-known/ucp",
            flush=True,
        )
        print("  Press Ctrl+C to stop all 4 servers cleanly.\n", flush=True)

        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        _shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
