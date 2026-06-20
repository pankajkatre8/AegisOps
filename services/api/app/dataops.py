"""
Phase 8 — Unified data-pipeline healing.

The same self-healing engine, applied to DATA instead of services. A data
pipeline is a lineage DAG of datasets; each dataset has quality checks
(schema / volume / nulls / freshness). When a downstream dataset fails, we
causal-trace UP the lineage to the originating job (exactly like service RCA,
but over data lineage), then remediate: quarantine the bad data and backfill
from the origin. Proofs share the same audit trail as infra remediation —
one control plane for "is my service up?" AND "is my data trustworthy?".

Lightweight on purpose: production would use Great Expectations (checks),
OpenLineage + Marquez (lineage). Those concepts are implemented here directly
so it runs on the dev VM; the real tools are the Oracle Cloud upgrade.
"""
import os
import json
import time

import networkx as nx
import redis.asyncio as aioredis

_r = aioredis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"), decode_responses=True)
RUN_KEY = "aegisops:dataops:lastrun"

# the demo pipeline: job -> dataset, wired by lineage (upstream dataset)
STAGES = [
    {"job": "ingest_orders",    "dataset": "raw_orders",    "upstream": None},
    {"job": "clean_orders",     "dataset": "clean_orders",  "upstream": "raw_orders"},
    {"job": "aggregate_revenue", "dataset": "daily_revenue", "upstream": "clean_orders"},
]

REQUIRED_COLUMNS = ["order_id", "customer_id", "amount", "currency"]
KEY_COLUMN = "customer_id"
MIN_ROWS = 500
MAX_AGE_S = 3600


def _healthy_dataset() -> dict:
    return {"row_count": 1000, "columns": list(REQUIRED_COLUMNS), "null_count": 0, "age_s": 30}


def _apply_defect(ds: dict, defect: str) -> dict:
    ds = {**ds, "columns": list(ds["columns"])}
    if defect == "schema":
        ds["columns"] = [c for c in ds["columns"] if c != "amount"]   # dropped/renamed column
    elif defect == "nulls":
        ds["null_count"] = 300
    elif defect == "volume":
        ds["row_count"] = 50
    return ds


def run_checks(ds: dict) -> dict:
    """Great-Expectations-style data-quality checks on one dataset."""
    failed = []
    missing = [c for c in REQUIRED_COLUMNS if c not in ds["columns"]]
    if missing:
        failed.append({"check": "schema", "detail": f"missing columns {missing}"})
    if ds["row_count"] < MIN_ROWS:
        failed.append({"check": "volume", "detail": f"{ds['row_count']} rows < {MIN_ROWS}"})
    if ds["null_count"] > 0:
        failed.append({"check": "nulls", "detail": f"{ds['null_count']} nulls in {KEY_COLUMN}"})
    if ds["age_s"] > MAX_AGE_S:
        failed.append({"check": "freshness", "detail": f"stale by {ds['age_s']}s"})
    return {"passed": not failed, "failed_checks": failed}


async def run(bug_stage: str | None = None, bug_type: str | None = None) -> dict:
    """Execute the pipeline. A bug at a stage corrupts its dataset and propagates downstream."""
    datasets = {}
    defect = None
    for st in STAGES:
        if bug_stage == st["job"] and bug_type:
            defect = bug_type                      # bug originates here
        ds = _healthy_dataset()
        if defect:                                 # this stage or an upstream is corrupted
            ds = _apply_defect(ds, defect)
        datasets[st["dataset"]] = {
            "job": st["job"], "upstream": st["upstream"],
            "quality": ds, "checks": run_checks(ds),
        }
    run_doc = {
        "ts": time.time(),
        "bug": {"stage": bug_stage, "type": bug_type} if bug_stage else None,
        "datasets": datasets,
    }
    await _r.set(RUN_KEY, json.dumps(run_doc))
    return run_doc


async def last_run() -> dict | None:
    raw = await _r.get(RUN_KEY)
    return json.loads(raw) if raw else None


def lineage_graph(datasets: dict) -> nx.DiGraph:
    G = nx.DiGraph()
    for name, info in datasets.items():
        G.add_node(name, job=info["job"], passed=info["checks"]["passed"])
    for name, info in datasets.items():
        if info["upstream"]:
            G.add_edge(info["upstream"], name)      # upstream dataset -> downstream
    return G


def diagnose(run_doc: dict) -> dict:
    """Causal-trace failing data quality to the originating job (most-upstream failure)."""
    ds = run_doc["datasets"]
    G = lineage_graph(ds)
    failing = [n for n in G.nodes if not G.nodes[n]["passed"]]
    if not failing:
        return {"data_incident": False}

    # root cause = a failing dataset with no failing ancestor upstream
    roots = [n for n in failing if not any(a in failing for a in nx.ancestors(G, n))]
    root = roots[0] if roots else failing[0]
    downstream = [n for n in failing if n != root and nx.has_path(G, root, n)]
    path = nx.shortest_path(G, root, downstream[-1]) if downstream else [root]

    return {
        "data_incident": True,
        "root_cause_dataset": root,
        "root_cause_job": ds[root]["job"],
        "failed_checks": ds[root]["checks"]["failed_checks"],
        "affected_datasets": failing,
        "propagation_path": path,
    }
