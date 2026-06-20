"""
Phase 5 — Verifiable remediation: blast-radius, autonomy ladder, proof store,
and the actor that executes a fix on production.

Audit trail (proofs), autonomy config, and action track-records live in Redis.
"""
import os
import json
import time

import docker
import httpx
import networkx as nx
import redis.asyncio as aioredis

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
_r = aioredis.from_url(REDIS_URL, decode_responses=True)

# Autonomy Ladder (per action type):
#   L0 observe · L1 suggest · L2 approve-to-act · L3 auto-on-known
#   L4 auto-on-novel-with-rollback · L5 full
DEFAULT_AUTONOMY = {"restart": 3, "scale": 2, "rollback": 2, "reroute": 2}

LADDER = {
    0: "observe", 1: "suggest", 2: "approve-to-act",
    3: "auto-on-known", 4: "auto-on-novel", 5: "full",
}


# ---------- blast radius ----------

def blast_radius(G: nx.DiGraph, service: str) -> dict:
    """Services impacted by acting on `service` = everything that (transitively) calls it."""
    if service not in G:
        return {"count": 0, "affected": []}
    affected = sorted(nx.ancestors(G, service))
    return {"count": len(affected), "affected": affected}


# ---------- autonomy config ----------

async def get_autonomy() -> dict:
    cfg = await _r.hgetall("aegisops:autonomy")
    if not cfg:
        await _r.hset("aegisops:autonomy", mapping={k: str(v) for k, v in DEFAULT_AUTONOMY.items()})
        cfg = {k: str(v) for k, v in DEFAULT_AUTONOMY.items()}
    return {k: int(v) for k, v in cfg.items()}


async def autonomy_level(action: str) -> int:
    cfg = await get_autonomy()
    return cfg.get(action, 1)


async def set_autonomy(action: str, level: int) -> dict:
    await _r.hset("aegisops:autonomy", action, str(level))
    return await get_autonomy()


def ladder_name(level: int) -> str:
    return f"L{level} ({LADDER.get(level, '?')})"


# ---------- action track record (earned autonomy) ----------

async def action_known(action: str) -> bool:
    return int(await _r.hget("aegisops:action_success", action) or 0) >= 1


async def record_success(action: str) -> None:
    await _r.hincrby("aegisops:action_success", action, 1)


# ---------- proof store (audit trail) ----------

async def store_proof(proof: dict) -> str:
    seq = await _r.incr("aegisops:proof_seq")
    pid = f"proof-{seq}"
    proof["id"] = pid
    await _r.set(f"aegisops:proof:{pid}", json.dumps(proof))
    await _r.lpush("aegisops:proof_ids", pid)
    return pid


async def get_proof(pid: str) -> dict | None:
    raw = await _r.get(f"aegisops:proof:{pid}")
    return json.loads(raw) if raw else None


async def update_proof(proof: dict) -> None:
    await _r.set(f"aegisops:proof:{proof['id']}", json.dumps(proof))


async def list_proofs(limit: int = 20) -> list[dict]:
    ids = await _r.lrange("aegisops:proof_ids", 0, limit - 1)
    out = []
    for pid in ids:
        p = await get_proof(pid)
        if p:
            out.append(p)
    return out


# ---------- actor: execute a remediation on production ----------

def execute_restart(service: str) -> dict:
    """Restart the production container for `service` (clears its in-memory fault)."""
    try:
        c = docker.from_env()
        cts = c.containers.list(
            all=True, filters={"label": f"com.docker.compose.service=demo-{service}"}
        )
        if not cts:
            return {"ok": False, "error": f"no container for demo-{service}"}
        cts[0].restart()
        return {"ok": True, "restarted": cts[0].name}
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def verify_prod(n: int = 10) -> dict:
    """Probe the prod chain after a fix to confirm recovery."""
    lats, errors = [], 0
    async with httpx.AsyncClient(timeout=10.0) as client:
        for _ in range(n):
            t = time.perf_counter()
            try:
                r = await client.get("http://demo-frontend:8000/")
                if r.status_code >= 500:
                    errors += 1
            except Exception:
                errors += 1
            lats.append((time.perf_counter() - t) * 1000)
    lats.sort()
    return {
        "requests": n,
        "error_rate": round(errors / n, 3),
        "p95_latency_ms": round(lats[min(n - 1, int(0.95 * n))], 1),
    }


def twin_improved(before: dict, after: dict) -> bool:
    """Did the fix make the twin healthy? (low errors + much lower latency)."""
    if not before or not after:
        return False
    return after.get("error_rate", 1.0) <= 0.2 and \
        after.get("p95_latency_ms", 9e9) <= max(300.0, before.get("p95_latency_ms", 0) * 0.6)
