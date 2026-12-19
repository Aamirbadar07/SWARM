"""Launch from any directory with the project interpreter."""

import os
import sys
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

root = Path(__file__).resolve().parent
os.chdir(root)
load_dotenv(root / ".env", override=False)
if __name__ == "__main__":
    if not (root / "frontend/out/index.html").exists():
        sys.exit("Build frontend first. See README.md")
    deployed = os.getenv("SWARM_DEPLOYED") == "1"
    # Render publishes the service's own https URL; use it unless overridden.
    if deployed and not os.getenv("APP_ORIGIN") and os.getenv("RENDER_EXTERNAL_URL"):
        os.environ["APP_ORIGIN"] = os.environ["RENDER_EXTERNAL_URL"]
    # Require explicit durable database (Firestore or PostgreSQL) or explicit SQLite for single-instance demo.
    if deployed and not (
        os.getenv("DATABASE_URL", "").startswith(
            ("firestore://", "postgresql", "sqlite")
        )
        and os.getenv("APP_ORIGIN")
    ):
        sys.exit(
            "Set DATABASE_URL (firestore://, postgresql, or sqlite) and APP_ORIGIN for deployment"
        )
    port = int(os.getenv("PORT", "8765"))
    role = os.getenv("SWARM_ROLE", "platform").strip().lower()
    if role == "merchant":
        uvicorn.run(
            "merchants.ucp_server:build_deployed_merchant_app",
            factory=True,
            host="0.0.0.0" if deployed else "127.0.0.1",
            port=port,
        )
        sys.exit(0)
    if deployed and os.getenv("SWARM_UCP_ENABLED", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        from backend.ucp_api import validate_deployed_ucp_config

        validate_deployed_ucp_config()
    if not deployed:
        print(f"SWARM sandbox http://127.0.0.1:{port}", flush=True)
    uvicorn.run(
        "backend.main:app", host="0.0.0.0" if deployed else "127.0.0.1", port=port
    )
