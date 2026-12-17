"""Stop a running SWARM server, and nothing else.

Usage: python scripts/stop.py [port ...]   (default: 8765 and 8766)
A process is stopped only if its port answers /api/health as SWARM and the
process id is the one listening on 127.0.0.1 at that port.
"""

import json
import subprocess
import sys
from urllib.request import ProxyHandler, build_opener


def is_swarm(port):
    try:
        with build_opener(ProxyHandler({})).open(
            f"http://127.0.0.1:{port}/api/health", timeout=1
        ) as r:
            return json.load(r).get("sandbox") is True
    except (OSError, ValueError):
        return False


def listener_pid(port):
    out = subprocess.run(
        ["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True
    ).stdout
    for row in out.splitlines():
        cols = row.split()
        if (
            len(cols) == 5
            and cols[3] == "LISTENING"
            and cols[1]
            in (
                f"127.0.0.1:{port}",
                f"0.0.0.0:{port}",
            )
        ):
            return int(cols[4])
    return None


def stop(port):
    if not is_swarm(port):
        print(f"Port {port}: no SWARM server running.")
        return
    pid = listener_pid(port)
    if not pid:
        print(
            f"Port {port}: SWARM answers but its process was not found. Close its window instead."
        )
        return
    # SQLite commits are atomic, so a forced stop cannot leave a half-written order.
    result = subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True
    )
    print(
        f"Port {port}: "
        + (
            "stopped SWARM (process " + str(pid) + ")."
            if result.returncode == 0
            else "could not stop process " + str(pid) + "."
        )
    )


if __name__ == "__main__":
    if sys.platform != "win32":
        sys.exit("On macOS or Linux press Ctrl+C in the server terminal.")
    for port in [int(p) for p in sys.argv[1:]] or [8765, 8766]:
        stop(port)
