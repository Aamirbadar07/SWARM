"""Check that this machine can run SWARM. Prints names, never secret values.

Usage: python scripts/doctor.py
Exit code 0 means SWARM can start; 1 means at least one check failed.
"""

import importlib.util
import json
import os
import socket
import sys
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]
failed = False


def report(ok, message, fix=""):
    global failed
    tag = {True: "OK  ", False: "FAIL", None: "WARN"}[ok]
    print(
        f"[{tag}] {message}" + (f"\n       -> {fix}" if fix and ok is not True else "")
    )
    failed |= ok is False


def check_python():
    v = sys.version_info
    report(
        v >= (3, 12),
        f"Python {v.major}.{v.minor}.{v.micro}",
        "Install Python 3.14 from https://www.python.org/downloads/ then run SETUP-SWARM.cmd",
    )
    if (v.major, v.minor) != (3, 14):
        report(
            None, "Only Python 3.14 has been tested", "Other 3.12+ versions may work"
        )
    if ".runtime" not in Path(sys.prefix).parts:
        report(
            None,
            "Not running from the project environment (.runtime)",
            "Run SETUP-SWARM.cmd",
        )


def check_packages():
    required = [
        "fastapi",
        "uvicorn",
        "sqlalchemy",
        "pydantic",
        "httpx",
        "jsonschema",
        "dotenv",
    ]
    missing = [m for m in required if importlib.util.find_spec(m) is None]
    report(
        not missing,
        "Runtime packages installed"
        if not missing
        else "Missing packages: " + ", ".join(missing),
        "Run SETUP-SWARM.cmd (needs internet once)",
    )
    if importlib.util.find_spec("google.adk") is None:
        report(
            None,
            "Google ADK not installed: Gemini mode unavailable",
            "Run SETUP-SWARM.cmd",
        )


def check_frontend():
    report(
        (ROOT / "frontend/out/index.html").is_file(),
        "Frontend build present (frontend/out)",
        "Install Node.js 20.9+ and run: npm --prefix frontend ci && npm --prefix frontend run build",
    )


def check_config():
    from dotenv import dotenv_values

    env = {**dotenv_values(ROOT / ".env"), **os.environ}
    mode = env.get("SWARM_MODE") or "local"
    report(
        mode in ("local", "auto", "gemini"),
        f"SWARM_MODE={mode}",
        "Use local, auto or gemini in .env",
    )
    flags = {
        "Gemini": ("SWARM_ALLOW_MODEL", ["GOOGLE_API_KEY", "GEMINI_MODEL"]),
        "OpenRouter Free": ("SWARM_ALLOW_OPENROUTER", ["OPENROUTER_API_KEY"]),
        "NVIDIA": ("SWARM_ALLOW_NVIDIA", ["NVIDIA_API_KEY", "NVIDIA_MODEL"]),
    }
    for name, (flag, needs) in flags.items():
        if env.get(flag) == "yes":
            missing = [n for n in needs if not env.get(n)]
            report(
                None if missing else True,
                f"{name} enabled"
                + (f" but {', '.join(missing)} not set" if missing else ""),
                f"Set {', '.join(missing)} in your private environment, or set {flag}=no",
            )
    if mode == "gemini" and env.get("SWARM_ALLOW_MODEL") != "yes":
        report(
            False,
            "SWARM_MODE=gemini requires SWARM_ALLOW_MODEL=yes",
            "Or use SWARM_MODE=local",
        )
    if env.get("SWARM_DEPLOYED") == "1":
        report(
            env.get("DATABASE_URL", "").startswith(("postgresql", "sqlite"))
            and bool(env.get("APP_ORIGIN") or env.get("RENDER_EXTERNAL_URL")),
            "Deployed mode needs an explicit DATABASE_URL and APP_ORIGIN",
            "See docs/DEPLOYMENT.md",
        )
    url = env.get("DATABASE_URL", "")
    if not url or url.startswith("sqlite"):
        report(
            os.access(ROOT, os.W_OK), "Project folder writable for the SQLite database"
        )


def check_port():
    port = int(os.getenv("PORT", "8765"))
    with socket.socket() as s:
        s.settimeout(0.5)
        busy = s.connect_ex(("127.0.0.1", port)) == 0
    if not busy:
        return report(True, f"Port {port} is free")
    try:
        with build_opener(ProxyHandler({})).open(
            f"http://127.0.0.1:{port}/api/health", timeout=1
        ) as r:
            swarm = json.load(r).get("sandbox") is True
    except (OSError, ValueError):
        swarm = False
    report(
        True if swarm else False,
        f"Port {port} "
        + ("already serves SWARM" if swarm else "is used by another program"),
        "Close that program, or start SWARM on another port: set PORT=8775 before START-SWARM.cmd",
    )


if __name__ == "__main__":
    print("SWARM environment check")
    check_python()
    check_packages()
    check_frontend()
    if not failed:
        check_config()
        check_port()
    print("Result:", "problems found" if failed else "ready")
    sys.exit(1 if failed else 0)
