"""
AegisOps API gateway — the brain's entrypoint.

Phase 0 scope: prove the control plane can see and poke the target system.
  - /health                         liveness
  - /api/v1/services                registry of monitored targets + live health
  - /api/v1/services/{name}/fault   inject / clear a fault (drives the demo)

Later phases plug detector, causal, twin, verifier, autonomy, actor behind this.
"""
import os
import time
import asyncio

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import topology as topo
from . import rca as rca_engine
from . import narrator
from . import twin as twin_mod
from . import policy
from . import remediation as rem
from . import rl
from . import simulator as sim
from . import predictor
from . import dataops
from . import finops
from . import postmortem as pm

# Registry of monitored targets. In later phases this is auto-discovered
# from traces; in Phase 0 it's declared via env (compose sets it).
def _parse_registry() -> dict[str, str]:
    # format: "name=url,name=url"
    raw = os.getenv("TARGETS", "")
    reg = {}
    for pair in raw.split(","):
        pair = pair.strip()
        if "=" in pair:
            name, url = pair.split("=", 1)
            reg[name.strip()] = url.strip()
    return reg


TARGETS = _parse_registry()

app = FastAPI(title="AegisOps API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def _warm_llm():
    # Load the LLM into memory in the background so the first RCA narration is fast.
    asyncio.create_task(narrator.warmup())


@app.get("/health")
async def health():
    return {"service": "aegisops-api", "status": "ok", "targets": len(TARGETS)}


@app.get("/api/v1/services")
async def list_services():
    """List monitored targets with their current health."""
    out = []
    async with httpx.AsyncClient(timeout=3.0) as client:
        for name, url in TARGETS.items():
            entry = {"name": name, "url": url, "status": "unknown"}
            try:
                r = await client.get(f"{url}/health")
                entry["status"] = "up" if r.status_code == 200 else "degraded"
            except Exception:
                entry["status"] = "down"
            out.append(entry)
    return {"services": out}


class FaultRequest(BaseModel):
    type: str               # latency | error | crash | leak
    rate: float = 1.0
    latency_ms: int = 800


def _resolve(name: str) -> str:
    if name not in TARGETS:
        raise HTTPException(status_code=404, detail=f"unknown service '{name}'")
    return TARGETS[name]


@app.post("/api/v1/services/{name}/fault")
async def inject_fault(name: str, req: FaultRequest):
    url = _resolve(name)
    async with httpx.AsyncClient(timeout=3.0) as client:
        r = await client.post(f"{url}/fault", json=req.model_dump())
        return r.json()


@app.delete("/api/v1/services/{name}/fault")
async def clear_fault(name: str):
    url = _resolve(name)
    async with httpx.AsyncClient(timeout=3.0) as client:
        r = await client.delete(f"{url}/fault")
        return r.json()


# ---------- Phase 2: topology + causal graph ----------

@app.get("/api/v1/topology")
async def get_topology(lookback_s: int = 600, max_traces: int = 60):
    """Service dependency graph discovered from traces (edges = caller -> callee)."""
    G = await topo.build_topology(lookback_s, max_traces)
    return topo.graph_to_dict(G)


@app.get("/api/v1/causal")
async def get_causal(lookback_s: int = 600, max_traces: int = 60):
    """Causal skeleton for failure propagation (edges = callee -> caller).

    A backend's degradation propagates UP to its callers, so this reversed
    graph is the structure root-cause analysis walks from symptom to cause.
    """
    G = await topo.build_topology(lookback_s, max_traces)
    return topo.graph_to_dict(G.reverse(copy=True))


@app.get("/topology")
async def topology_viewer():
    """Live, auto-refreshing topology map (standalone HTML)."""
    return FileResponse(os.path.join(os.path.dirname(__file__), "static", "topology.html"))


# ---------- Phase 3: causal RCA + LLM narrator ----------

@app.get("/api/v1/rca")
async def root_cause_analysis(lookback_s: int = 600, max_traces: int = 60,
                             narrate: bool = True, compare: bool = False):
    """Diagnose the current incident via the causal engine.

    narrate=true  -> add a plain-English explanation from the LLM (it explains, not decides).
    compare=true  -> also run the naive-LLM baseline, to contrast the two approaches.
    """
    G = await topo.build_topology(lookback_s, max_traces)
    verdict = rca_engine.analyze(G)

    if narrate:
        verdict["narrative"] = await narrator.narrate(verdict)

    if compare and verdict.get("incident"):
        graph = topo.graph_to_dict(G)
        verdict["naive_llm_baseline"] = await narrator.naive_llm_rca(graph["nodes"], graph["edges"])

    return verdict


# ---------- Phase 4: digital twin ----------

@app.get("/api/v1/twin/status")
async def twin_status():
    return await asyncio.to_thread(twin_mod.status)


@app.delete("/api/v1/twin")
async def twin_destroy():
    return await asyncio.to_thread(twin_mod.destroy)


@app.post("/api/v1/twin/replay")
async def twin_replay(service: str | None = None, type: str | None = None,
                      latency_ms: int = 1200, rate: float = 1.0, lookback_s: int = 150):
    """Clone the chain into a sandbox and replay an incident into it.

    With no params, derives the incident from the current causal RCA verdict;
    otherwise replays the explicit fault you pass.
    """
    derived_from = None
    if not service:
        G = await topo.build_topology(lookback_s, 60)
        rc = (rca_engine.analyze(G) or {}).get("root_cause")
        if rc:
            service = rc["service"]
            type = "error" if "error" in rc["type"] else "latency"
            latency_ms = int(rc.get("self_latency_ms") or 1200)
            derived_from = "causal-rca"

    fault = {"service": service, "type": type, "latency_ms": latency_ms, "rate": rate} \
        if service and type else None

    await asyncio.to_thread(twin_mod.create, fault)
    ready = await twin_mod.wait_ready()
    health = await twin_mod.probe() if ready else {"error": "twin not ready"}
    return {
        "derived_from": derived_from,
        "replayed_fault": fault,
        "twin_ready": ready,
        "twin_health": health,           # the incident reproduced safely off-prod
        "twin": await asyncio.to_thread(twin_mod.status),
    }


@app.post("/api/v1/twin/test-fix")
async def twin_test_fix(action: str = "restart"):
    """Apply a candidate remediation in the twin and re-measure (Phase-5 preview).

    'restart' recreates the chain clean (the in-memory fault is gone) — so a
    healthy twin afterwards means the fix would work, proven without touching prod.
    """
    await asyncio.to_thread(twin_mod.create, None)
    ready = await twin_mod.wait_ready()
    health = await twin_mod.probe() if ready else {"error": "twin not ready"}
    return {"action": action, "twin_ready": ready, "twin_health_after_fix": health}


# ---------- Phase 5: verifiable remediation + autonomy ladder ----------

async def _twin_dry_run(fault: dict) -> dict:
    """Replay the incident into the twin, apply the fix, measure before/after."""
    await asyncio.to_thread(twin_mod.create, fault)
    await twin_mod.wait_ready()
    before = await twin_mod.probe()
    await asyncio.to_thread(twin_mod.create, None)   # restart-clean = the fix
    await twin_mod.wait_ready()
    after = await twin_mod.probe()
    await asyncio.to_thread(twin_mod.destroy)
    return {"before": before, "after": after, "passed": rem.twin_improved(before, after)}


async def _build_proof(lookback_s: int) -> dict | None:
    """Run the full gauntlet and return a proof artifact (not yet executed)."""
    G = await topo.build_topology(lookback_s, 60)
    verdict = rca_engine.analyze(G)
    if not verdict.get("incident") or not verdict.get("root_cause"):
        return None

    rc = verdict["root_cause"]
    service, action = rc["service"], "restart"
    fault = {
        "service": service,
        "type": "error" if "error" in rc["type"] else "latency",
        "latency_ms": int(rc.get("self_latency_ms") or 1200),
        "rate": 1.0,
    }

    blast = rem.blast_radius(G, service)
    dry_run = await _twin_dry_run(fault)
    level = await rem.autonomy_level(action)
    known = await rem.action_known(action)
    rl_rec = await rl.best_action(fault["type"])   # learned policy's recommendation (Phase 6)

    decision = await policy.evaluate({
        "action": action, "service": service,
        "blast_radius": blast["count"],
        "autonomy_level": level, "action_type_known": known,
        "twin_passed": dry_run["passed"],
    })

    if not decision["allow"]:
        status = "blocked"
    elif decision["require_approval"]:
        status = "awaiting_approval"
    else:
        status = "auto_approved"

    return {
        "ts": time.time(),
        "incident": {"root_cause": rc, "propagation_path": verdict.get("propagation_path")},
        "action": {"type": action, "target": service},
        "rl_recommendation": rl_rec,   # what the learned policy suggests + its confidence
        "blast_radius": blast,
        "twin_dry_run": dry_run,
        "policy": decision,
        "autonomy": {"level": level, "ladder": rem.ladder_name(level),
                     "action_known": known, "decision": status},
        "execution": None,
        "status": status,
    }


async def _execute(proof: dict) -> dict:
    service = proof["action"]["target"]
    result = await asyncio.to_thread(rem.execute_restart, service)
    await asyncio.sleep(3)
    verify = await rem.verify_prod()
    proof["execution"] = {"executed": result.get("ok", False), "result": result, "verify": verify}
    if result.get("ok"):
        await rem.record_success(proof["action"]["type"])
    return proof


@app.post("/api/v1/remediate")
async def remediate(lookback_s: int = 150, dry_run_only: bool = False):
    """Diagnose -> blast-radius -> twin dry-run -> policy -> autonomy gate -> (maybe) act."""
    proof = await _build_proof(lookback_s)
    if proof is None:
        return {"incident": False, "message": "no active incident to remediate"}

    if proof["status"] == "auto_approved" and not dry_run_only:
        proof = await _execute(proof)
        proof["status"] = "auto_executed"

    pid = await rem.store_proof(proof)
    return proof


@app.post("/api/v1/remediate/approve")
async def remediate_approve(proof_id: str):
    """Human approves a pending remediation; execute it now."""
    proof = await rem.get_proof(proof_id)
    if not proof:
        raise HTTPException(404, f"unknown proof '{proof_id}'")
    if proof["status"] != "awaiting_approval":
        raise HTTPException(409, f"proof is '{proof['status']}', not awaiting_approval")
    proof = await _execute(proof)
    proof["status"] = "approved_executed"
    proof["autonomy"]["decision"] = "approved_executed"
    await rem.update_proof(proof)
    return proof


@app.get("/api/v1/proofs")
async def list_proofs(limit: int = 20):
    return {"proofs": await rem.list_proofs(limit)}


@app.get("/api/v1/autonomy")
async def get_autonomy():
    cfg = await rem.get_autonomy()
    return {"ladder": rem.LADDER, "levels": cfg}


@app.put("/api/v1/autonomy")
async def set_autonomy(action: str, level: int):
    if not 0 <= level <= 5:
        raise HTTPException(400, "level must be 0-5")
    return {"levels": await rem.set_autonomy(action, level)}


# ---------- Phase 6: chaos-as-curriculum + RL ----------

@app.post("/api/v1/learn/train")
async def learn_train(episodes: int = 2000, seed: int = 0):
    """Self-train the remediation policy via chaos episodes (no human labels)."""
    q, curve = await asyncio.to_thread(rl.train_sync, episodes, seed)
    await rl.save_q(q)
    learned = rl.eval_policy(q)
    baseline = rl.eval_policy(None, fixed_action="restart")   # always-restart baseline
    return {
        "episodes": episodes,
        "learning_curve": curve,
        "policy": rl.policy_from_q(q),
        "learned_vs_baseline": {
            "learned": learned,
            "always_restart_baseline": baseline,
            "reward_improvement": round(learned["avg_reward"] - baseline["avg_reward"], 3),
        },
    }


@app.get("/api/v1/learn/policy")
async def learn_policy():
    q = await rl.load_q()
    if not q:
        return {"trained": False, "message": "run POST /api/v1/learn/train first"}
    return {"trained": True, "policy": rl.policy_from_q(q)}


@app.post("/api/v1/learn/validate")
async def learn_validate(episodes: int = 1000):
    """Check the learned policy picks a genuinely-effective action per fault type."""
    q = await rl.load_q()
    if not q:
        return {"trained": False, "message": "run training first"}
    pol = rl.policy_from_q(q)
    checks = {}
    for ft in sim.FAULT_TYPES:
        best = pol[ft]["best_action"]
        # "effective" = simulator gives this action a real chance of healing this fault
        checks[ft] = {"best_action": best, "effective": sim._SUCCESS[best][ft] >= 0.5}
    return {
        "greedy_eval": rl.eval_policy(q, episodes=episodes),
        "per_fault": checks,
        "policy_correct": all(c["effective"] for c in checks.values()),
    }


# ---------- Phase 7: predictive failure detection ----------

@app.get("/api/v1/predict")
async def predict(window_min: int = 10):
    """Forecast which SLOs will breach, and when — before they actually do."""
    preds = await predictor.predict_all(window_min)
    warnings = [p for p in preds if p["will_breach"]]
    return {
        "predictions": preds,
        "early_warnings": warnings,
        "soonest": warnings[0] if warnings else None,
    }


# ---------- Phase 8: unified data-pipeline healing ----------

@app.post("/api/v1/data/run")
async def data_run(stage: str | None = None, type: str | None = None):
    """Run the demo data pipeline; optionally seed a bug (stage=clean_orders type=schema|nulls|volume)."""
    return await dataops.run(stage, type)


@app.get("/api/v1/data/lineage")
async def data_lineage():
    run = await dataops.last_run()
    if not run:
        return {"message": "no run yet — POST /api/v1/data/run first"}
    G = dataops.lineage_graph(run["datasets"])
    return {
        "datasets": [{"id": n, **G.nodes[n]} for n in G.nodes],
        "lineage": [{"upstream": u, "downstream": v} for u, v in G.edges],
    }


@app.get("/api/v1/data/diagnose")
async def data_diagnose():
    """Causal RCA over the last pipeline run's data-quality failures."""
    run = await dataops.last_run()
    if not run:
        return {"message": "no run yet"}
    return dataops.diagnose(run)


@app.post("/api/v1/data/remediate")
async def data_remediate():
    """Quarantine bad data + backfill from the originating job; record a proof."""
    run = await dataops.last_run()
    if not run:
        return {"message": "no run yet"}
    diag = dataops.diagnose(run)
    if not diag.get("data_incident"):
        return {"message": "no data incident to remediate", "diagnosis": diag}

    root = diag["root_cause_dataset"]
    affected = diag["affected_datasets"]
    # backfill = re-run the pipeline clean from the origin
    backfill = await dataops.run(None, None)
    recovered = backfill["datasets"][root]["checks"]["passed"]

    proof = {
        "ts": time.time(),
        "domain": "data",
        "incident": {"root_cause_dataset": root, "root_cause_job": diag["root_cause_job"],
                     "failed_checks": diag["failed_checks"], "propagation_path": diag["propagation_path"]},
        "action": {"type": "quarantine+backfill", "target": root},
        "actions_taken": [f"quarantine {affected}", f"backfill from {root}"],
        "recommended_fix": f"fix the {', '.join(c['check'] for c in diag['failed_checks'])} "
                           f"defect in the '{diag['root_cause_job']}' job",
        "execution": {"executed": True, "backfill_recovered": recovered},
        "status": "auto_executed" if recovered else "failed",
    }
    pid = await rem.store_proof(proof)   # SAME audit trail as infra remediation
    return proof


# ---------- Phase 9: FinOps + GreenOps ----------

@app.get("/api/v1/finops")
async def finops_report():
    """Cost-waste + carbon analysis with right-sizing recommendations."""
    return await finops.analyze()


# ---------- Phase 10: postmortems, overview, dashboard ----------

@app.post("/api/v1/postmortem")
async def postmortem(proof_id: str | None = None):
    """Generate a blameless postmortem from a proof in the audit trail (latest if unset)."""
    return await pm.generate(proof_id)


@app.get("/api/v1/overview")
async def overview():
    """Single aggregated snapshot for the mission-control dashboard. Resilient: partial on errors."""
    out: dict = {}

    async with httpx.AsyncClient(timeout=3.0) as client:
        svcs = []
        for name, url in TARGETS.items():
            try:
                r = await client.get(f"{url}/health")
                svcs.append({"name": name, "status": "up" if r.status_code == 200 else "degraded"})
            except Exception:
                svcs.append({"name": name, "status": "down"})
        out["services"] = svcs

    try:
        G = await topo.build_topology(120, 60)
        verdict = rca_engine.analyze(G)
        out["topology"] = {"nodes": G.number_of_nodes(), "edges": G.number_of_edges()}
        out["incident"] = (
            {"active": True, "root_cause": verdict["root_cause"],
             "propagation": verdict.get("propagation_path")}
            if verdict.get("incident") and verdict.get("root_cause")
            else {"active": False}
        )
    except Exception as e:
        out["topology"] = {"error": str(e)[:80]}
        out["incident"] = {"active": False, "note": "telemetry unavailable"}

    try:
        preds = await predictor.predict_all(10)
        out["predictions"] = [p for p in preds if p["will_breach"]]
    except Exception:
        out["predictions"] = []

    try:
        fin = await finops.analyze()
        out["finops"] = {"headline": fin["headline"], "totals": fin["totals"]}
    except Exception:
        out["finops"] = None

    try:
        q = await rl.load_q()
        out["learned_policy"] = rl.policy_from_q(q) if q else None
    except Exception:
        out["learned_policy"] = None

    try:
        out["autonomy"] = await rem.get_autonomy()
        out["recent_proofs"] = [
            {"id": p["id"], "domain": p.get("domain", "infra"),
             "action": p.get("action", {}).get("type"), "target": p.get("action", {}).get("target"),
             "status": p.get("status")}
            for p in await rem.list_proofs(6)
        ]
    except Exception:
        out["autonomy"], out["recent_proofs"] = {}, []

    return out


@app.get("/dashboard")
async def dashboard():
    """AegisOps mission-control dashboard (standalone HTML)."""
    return FileResponse(os.path.join(os.path.dirname(__file__), "static", "dashboard.html"))
