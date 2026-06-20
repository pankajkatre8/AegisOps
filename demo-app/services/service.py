"""
AegisOps demo microservice — the deliberately fragile target.

One generic service, parameterized by env vars into a dependency chain
(frontend -> orders -> payments). Supports runtime fault injection so
AegisOps has something real to detect, diagnose, and heal.

Env vars:
  SERVICE_NAME   logical name (e.g. "orders")
  DOWNSTREAM     comma-separated downstream base URLs (may be empty)
  PORT           port to listen on (default 8000)
"""
import os
import time
import asyncio
import random
import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel
from prometheus_client import Counter, Histogram, Gauge, generate_latest, CONTENT_TYPE_LATEST

SERVICE_NAME = os.getenv("SERVICE_NAME", "service")
DOWNSTREAM = [u.strip() for u in os.getenv("DOWNSTREAM", "").split(",") if u.strip()]
PORT = int(os.getenv("PORT", "8000"))

# ---- Prometheus metrics (used by Phase 1 observability) ----
REQ = Counter("demo_requests_total", "Total requests", ["service", "outcome"])
LAT = Histogram("demo_request_latency_seconds", "Request latency", ["service"])
MEM = Gauge("demo_memory_rss_bytes", "Process resident memory", ["service"])
CPU = Counter("demo_cpu_seconds_total", "Cumulative process CPU seconds", ["service"])
_cpu_last = [0.0]


def _cpu_seconds() -> float:
    t = os.times()
    return t.user + t.system


def _rss_bytes() -> int:
    """Current resident set size (used by Phase 7 to forecast memory leaks)."""
    try:
        with open("/proc/self/statm") as f:
            resident_pages = int(f.read().split()[1])
        return resident_pages * os.sysconf("SC_PAGE_SIZE")
    except Exception:
        return 0

# ---- Mutable fault state (set at runtime via /fault) ----
fault = {
    "type": None,      # latency | error | crash | leak | None
    "rate": 1.0,       # probability the fault triggers per request (0..1)
    "latency_ms": 0,   # extra delay for "latency"
}
_leak = []  # holds references to simulate a memory leak

# Optional initial fault from env — the digital twin uses this to replay an
# incident into a fresh clone at startup (no runtime /fault call needed).
if os.getenv("INIT_FAULT_TYPE"):
    fault.update(
        type=os.getenv("INIT_FAULT_TYPE"),
        rate=float(os.getenv("INIT_FAULT_RATE", "1.0")),
        latency_ms=int(os.getenv("INIT_FAULT_LATENCY_MS", "800")),
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.client = httpx.AsyncClient(timeout=5.0)
    yield
    await app.state.client.aclose()


app = FastAPI(title=f"demo-{SERVICE_NAME}", lifespan=lifespan)

# OpenTelemetry: distributed traces + logs to the collector (no-op if unset)
from telemetry import setup_telemetry  # noqa: E402
setup_telemetry(app, SERVICE_NAME)
log = logging.getLogger(SERVICE_NAME)


class Fault(BaseModel):
    type: str            # latency | error | crash | leak
    rate: float = 1.0
    latency_ms: int = 800


async def _maybe_apply_fault():
    """Apply the configured fault for this request, if it triggers."""
    if not fault["type"] or random.random() > fault["rate"]:
        return
    ftype = fault["type"]
    log.warning("fault triggered: type=%s service=%s", ftype, SERVICE_NAME)
    if ftype == "latency":
        # async sleep: delays THIS request without blocking the event loop,
        # so the service stays concurrent (realistic slow dependency).
        await asyncio.sleep(fault["latency_ms"] / 1000.0)
    elif ftype == "error":
        raise HTTPException(status_code=500, detail=f"{SERVICE_NAME}: injected error")
    elif ftype == "crash":
        # hard-exit the process; container/orchestrator will see it die
        os._exit(1)
    elif ftype == "leak":
        _leak.append(bytearray(5 * 1024 * 1024))  # +5MB per hit


@app.get("/health")
async def health():
    return {"service": SERVICE_NAME, "status": "ok"}


@app.get("/")
async def root():
    start = time.perf_counter()
    try:
        await _maybe_apply_fault()
        results = {}
        for url in DOWNSTREAM:
            r = await app.state.client.get(url + "/")
            r.raise_for_status()
            results[url] = r.json()
        REQ.labels(SERVICE_NAME, "ok").inc()
        return {"service": SERVICE_NAME, "ok": True, "downstream": results}
    except HTTPException:
        REQ.labels(SERVICE_NAME, "error").inc()
        raise
    except Exception as e:
        REQ.labels(SERVICE_NAME, "error").inc()
        raise HTTPException(status_code=502, detail=f"{SERVICE_NAME}: downstream failure: {e}")
    finally:
        LAT.labels(SERVICE_NAME).observe(time.perf_counter() - start)


@app.post("/fault")
async def set_fault(f: Fault):
    fault.update(type=f.type, rate=f.rate, latency_ms=f.latency_ms)
    return {"service": SERVICE_NAME, "fault": fault}


@app.delete("/fault")
async def clear_fault():
    fault.update(type=None, rate=1.0, latency_ms=0)
    _leak.clear()
    return {"service": SERVICE_NAME, "fault": "cleared"}


@app.get("/metrics")
async def metrics():
    MEM.labels(SERVICE_NAME).set(_rss_bytes())   # refresh memory gauge at scrape time
    cur = _cpu_seconds()                          # advance CPU counter by the delta since last scrape
    if cur > _cpu_last[0]:
        CPU.labels(SERVICE_NAME).inc(cur - _cpu_last[0])
        _cpu_last[0] = cur
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
