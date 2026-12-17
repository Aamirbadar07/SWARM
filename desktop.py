"""Windows desktop launch, including a second click while already running."""

import json
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parent
opener = build_opener(ProxyHandler({}))


def ready(url):
    try:
        with opener.open(url + "/api/health", timeout=0.7) as reply:
            return json.load(reply).get("sandbox") is True
    except (OSError, ValueError, AttributeError):
        return False


def show(url):
    for _ in range(100):
        if ready(url):
            if os.getenv("SWARM_NO_BROWSER") != "1":
                webbrowser.open(url)
            print("SWARM is ready at " + url, flush=True)
            return
        time.sleep(0.15)


def run():
    os.chdir(ROOT)
    missing = [
        name
        for name in [
            "frontend/out/index.html",
            "merchants/catalog.py",
            "backend/main.py",
            "shared/ucp/checkout.json",
        ]
        if not (ROOT / name).is_file()
    ]
    if missing:
        sys.exit(
            "Incomplete SWARM folder. Missing "
            + ", ".join(missing)
            + ". Run SETUP-SWARM.cmd, or extract the full release ZIP again."
        )
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
    if os.getenv("SWARM_DEPLOYED") == "1":
        sys.exit("Use start.py for a hosted server.")
    port = int(os.getenv("PORT", "8765"))
    url = f"http://127.0.0.1:{port}"
    with socket.socket() as sock:
        sock.settimeout(0.5)
        if sock.connect_ex(("127.0.0.1", port)) == 0:
            if ready(url):
                show(url)
                return
            sys.exit(f"Port {port} is busy. Another application is using it.")
    import uvicorn

    print("Keep this window open while using SWARM. Press Ctrl+C to stop.", flush=True)
    threading.Thread(target=show, args=(url,), daemon=True).start()
    uvicorn.run("backend.main:app", host="127.0.0.1", port=port)


if __name__ == "__main__":
    run()
