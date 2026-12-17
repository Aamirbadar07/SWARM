"""Measure a running local SWARM server (local mode). Read-only apart from its own demo sessions.

.runtime\\Scripts\\python.exe scripts\\bench.py [base_url]
"""

import statistics
import sys
import threading
import time

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
MSG = "Refreshments for 50 people under ₹5,000 before 4 PM"


def pct(xs, p):
    return sorted(xs)[min(len(xs) - 1, int(len(xs) * p))] * 1000


def plan(c):
    d = c.post("/api/sessions").json()
    t = time.perf_counter()
    d = c.post(
        f"/api/sessions/{d['id']}/messages", json={"rev": d["rev"], "message": MSG}
    ).json()
    while d["status"] == "planning":
        time.sleep(0.005)
        d = c.get(f"/api/sessions/{d['id']}").json()
    return d, time.perf_counter() - t


with httpx.Client(base_url=BASE, timeout=30) as c:
    c.get("/api/health")
    plans = [plan(c)[1] for _ in range(20)]
    d, _ = plan(c)
    url = f"/api/sessions/{d['id']}"
    reads = []
    for _ in range(200):
        t = time.perf_counter()
        c.get(url)
        reads.append(time.perf_counter() - t)

    # Reads while another client keeps the server busy replanning.
    stop = False

    def writer():
        with httpx.Client(base_url=BASE, timeout=30) as w:
            while not stop:
                plan(w)

    th = threading.Thread(target=writer)
    th.start()
    busy = []
    for _ in range(200):
        t = time.perf_counter()
        c.get(url)
        busy.append(time.perf_counter() - t)
    stop = True
    th.join()

print(
    f"plan request -> priced cart  p50 {pct(plans, 0.5):6.1f} ms  p95 {pct(plans, 0.95):6.1f} ms  (n=20)"
)
print(
    f"GET session (idle)           p50 {pct(reads, 0.5):6.1f} ms  p95 {pct(reads, 0.95):6.1f} ms  (n=200)"
)
print(
    f"GET session (during writes)  p50 {pct(busy, 0.5):6.1f} ms  p95 {pct(busy, 0.95):6.1f} ms  max {max(busy) * 1000:.1f} ms"
)
print(f"mean idle read {statistics.mean(reads) * 1000:.2f} ms")
