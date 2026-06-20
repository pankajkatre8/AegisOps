"""
Phase 4 — Digital Twin.

On an incident, AegisOps clones the affected service chain into throwaway
containers (same image, separate instances that are NOT in the production
request path), replays the incident's fault into the clone, and lets us probe
its behaviour — and test candidate fixes — without ever touching production.
The twin is torn down after use.

Implementation note: on this machine we use ephemeral Docker containers (the
k3s + eBPF "real" twin is deferred to the 24GB Oracle Cloud box — a full k3s
cluster does not fit the ~3.2GB Docker Desktop VM). The twin shares the compose
network but is logically isolated: nothing in production calls the twin-* nodes,
and the twin's downstreams point only at other twin-* nodes.
"""
import os
import asyncio
import time

import docker
import httpx

NETWORK = os.getenv("TWIN_NETWORK", "aegisops_default")
IMAGE = os.getenv("DEMO_IMAGE", "aegisops/demo-service:latest")
LABEL = {"aegisops.twin": "true"}

# the chain to clone: (service, downstream-service-or-None)
CHAIN = [("payments", None), ("orders", "payments"), ("frontend", "orders")]

# map causal-RCA fault types -> demo-service fault types
_FAULT_MAP = {"latency": "latency", "errors": "error", "errors+latency": "error"}


def _client():
    return docker.from_env()


def status() -> dict:
    c = _client()
    cts = c.containers.list(all=True, filters={"label": "aegisops.twin=true"})
    return {"containers": [{"name": x.name, "status": x.status} for x in cts]}


def destroy() -> dict:
    c = _client()
    removed = []
    for x in c.containers.list(all=True, filters={"label": "aegisops.twin=true"}):
        try:
            x.remove(force=True)
            removed.append(x.name)
        except Exception:
            pass
    return {"removed": removed}


def create(fault: dict | None) -> dict:
    """Spin up the twin chain; replay `fault` into the matching twin service via env."""
    c = _client()
    destroy()  # clean slate
    created = []
    for service, downstream in CHAIN:
        env = {"SERVICE_NAME": service}
        if downstream:
            env["DOWNSTREAM"] = f"http://twin-{downstream}:8000"
        if fault and fault.get("service") == service and fault.get("type"):
            env["INIT_FAULT_TYPE"] = _FAULT_MAP.get(fault["type"], fault["type"])
            env["INIT_FAULT_RATE"] = str(fault.get("rate", 1.0))
            env["INIT_FAULT_LATENCY_MS"] = str(int(fault.get("latency_ms", 1200)))
        ct = c.containers.run(
            IMAGE,
            name=f"twin-{service}",
            environment=env,
            network=NETWORK,
            labels=LABEL,
            detach=True,
            mem_limit="128m",   # keep the twin tiny on a small VM
        )
        created.append(ct.name)
    return {"created": created, "replayed_fault": fault}


async def wait_ready(timeout_s: float = 20.0) -> bool:
    deadline = time.time() + timeout_s
    async with httpx.AsyncClient(timeout=2.0) as client:
        while time.time() < deadline:
            try:
                if (await client.get("http://twin-frontend:8000/health")).status_code == 200:
                    return True
            except Exception:
                pass
            await asyncio.sleep(0.5)
    return False


async def probe(n: int = 12) -> dict:
    """Send synthetic traffic to the twin frontend and measure its health."""
    lats, errors = [], 0
    async with httpx.AsyncClient(timeout=10.0) as client:
        for _ in range(n):
            t = time.perf_counter()
            try:
                r = await client.get("http://twin-frontend:8000/")
                if r.status_code >= 500:
                    errors += 1
            except Exception:
                errors += 1
            lats.append((time.perf_counter() - t) * 1000)
    lats.sort()
    return {
        "requests": n,
        "error_rate": round(errors / n, 3),
        "avg_latency_ms": round(sum(lats) / n, 1),
        "p95_latency_ms": round(lats[min(n - 1, int(0.95 * n))], 1),
    }
