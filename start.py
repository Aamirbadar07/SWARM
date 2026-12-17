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
    if deployed and not (
        os.getenv("DATABASE_URL", "").startswith("postgresql")
        and os.getenv("APP_ORIGIN")
    ):
        sys.exit("Configure PostgreSQL and APP_ORIGIN before deployment")
    port = int(os.getenv("PORT", "8765"))
    if not deployed:
        print(f"SWARM sandbox http://127.0.0.1:{port}", flush=True)
    uvicorn.run(
        "backend.main:app", host="0.0.0.0" if deployed else "127.0.0.1", port=port
    )
