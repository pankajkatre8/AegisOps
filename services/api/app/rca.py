"""
Phase 3 — Causal Root-Cause Analysis.

The key idea that beats LLM-guessing:

  * Errors and latency both *propagate upward* (callee -> caller). During an
    incident, EVERY service on the path looks unhealthy, so raw metrics point
    at the symptom (the entrypoint), not the cause.
  * We isolate the cause two ways:
      - latency: use SELF latency (a node's own time, excluding what it spent
        waiting on its callees) instead of inclusive latency.
      - errors / general: the root cause is an anomalous node whose callees are
        all healthy — i.e. nothing it depends on explains its failure.
  * Counterfactual scoring: a candidate's strength = how many other anomalous
    services its failure explains (its anomalous ancestors in the call graph).
    "If this node were healthy, those services would recover."

The LLM never decides here — it only narrates the verdict (see narrator.py).
"""
import statistics

import networkx as nx

LAT_FLOOR_MS = 100.0   # ignore self-latency below this as noise
LAT_MULT = 3.0         # anomalous if self-latency > mult * median self-latency
ERR_THRESH = 0.10      # >10% error rate is anomalous


def _self_latency(G: nx.DiGraph, n: str) -> float:
    """Exclusive (self) p95 latency — the service's own work, excluding downstream.

    Computed correctly per-span in topology.py (p95 of per-span self-times), not
    by subtracting aggregate percentiles, which is mathematically unsound.
    """
    return G.nodes[n].get("self_latency_ms", 0.0)


def analyze(G: nx.DiGraph) -> dict:
    active = [n for n in G.nodes if G.nodes[n].get("requests", 0) > 0]
    if not active:
        return {"incident": False, "reason": "no traffic", "nodes": {}}

    self_lat = {n: _self_latency(G, n) for n in active}
    median_self = statistics.median(self_lat.values()) if self_lat else 0.0
    lat_cutoff = max(LAT_FLOOR_MS, LAT_MULT * median_self)

    info: dict[str, dict] = {}
    for n in active:
        err = G.nodes[n]["error_rate"]
        sl = self_lat[n]
        err_anom = err > ERR_THRESH
        lat_anom = sl > lat_cutoff
        info[n] = {
            "error_rate": err,
            "self_latency_ms": round(sl, 2),
            "inclusive_latency_ms": G.nodes[n]["p95_latency_ms"],
            "requests": G.nodes[n]["requests"],
            "error_anomaly": err_anom,
            "latency_anomaly": lat_anom,
            "anomalous": err_anom or lat_anom,
        }

    anomalous = [n for n in active if info[n]["anomalous"]]
    if not anomalous:
        return {"incident": False, "reason": "all healthy", "nodes": info}

    # Candidate root causes = anomalous nodes whose callees are all healthy
    # (nothing they depend on explains their failure -> the anomaly originates here).
    candidates = []
    for n in anomalous:
        anomalous_callees = [c for c in G.successors(n) if info[c]["anomalous"]]
        if anomalous_callees:
            continue  # a dependency is also broken -> not the origin
        explained = {a for a in nx.ancestors(G, n) if info[a]["anomalous"]} | {n}
        severity = info[n]["error_rate"] + min(info[n]["self_latency_ms"] / 1000.0, 5.0)
        candidates.append({
            "service": n,
            "type": _cause_type(info[n]),
            "explains": sorted(explained),
            "explains_count": len(explained),
            "self_latency_ms": info[n]["self_latency_ms"],
            "error_rate": info[n]["error_rate"],
            "severity": round(severity, 3),
        })

    # Rank: explains the most anomalies first, then by severity.
    candidates.sort(key=lambda c: (c["explains_count"], c["severity"]), reverse=True)

    # Symptoms are user-facing entrypoints that are hurting — either anomalous
    # themselves, erroring, or spending most of their time waiting on a slow
    # downstream (inclusive >> self). This captures the victim, not the cause.
    entrypoints = [n for n in active if G.in_degree(n) == 0]
    symptom_services = []
    for n in entrypoints:
        downstream_wait = info[n]["inclusive_latency_ms"] - info[n]["self_latency_ms"]
        if info[n]["anomalous"] or info[n]["error_rate"] > ERR_THRESH or downstream_wait > LAT_FLOOR_MS:
            symptom_services.append(n)
    if not symptom_services:
        symptom_services = sorted(anomalous, key=lambda n: G.in_degree(n))[:1]

    if not candidates:
        return {"incident": True, "root_cause": None,
                "reason": "anomalies form a cycle / no clear origin",
                "symptom_services": symptom_services, "nodes": info}

    top = candidates[0]
    confidence = round(top["explains_count"] / len(anomalous), 2)

    # A concrete propagation path symptom -> cause (for the narrative).
    path = None
    for s in symptom_services:
        if nx.has_path(G, s, top["service"]):
            path = nx.shortest_path(G, s, top["service"])
            break

    return {
        "incident": True,
        "root_cause": {
            "service": top["service"],
            "type": top["type"],
            "confidence": confidence,
            "self_latency_ms": top["self_latency_ms"],
            "error_rate": top["error_rate"],
            "explains": top["explains"],
        },
        "symptom_services": symptom_services,
        "propagation_path": path,
        "ranked_candidates": candidates,
        "nodes": info,
    }


def _cause_type(node_info: dict) -> str:
    if node_info["error_anomaly"] and node_info["latency_anomaly"]:
        return "errors+latency"
    if node_info["error_anomaly"]:
        return "errors"
    return "latency"
