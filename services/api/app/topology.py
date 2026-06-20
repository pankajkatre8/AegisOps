"""
Phase 2 — Service dependency graph + causal skeleton, discovered from traces.

Reads recent traces from Tempo, extracts cross-service call edges
(parent span in service A -> child span in service B), and builds a
NetworkX directed graph annotated with health stats. The causal skeleton
is the reversed graph: failures propagate callee -> caller, so that is the
structure root-cause analysis traverses in Phase 3.
"""
import os
import time
import asyncio

import httpx
import networkx as nx

TEMPO_URL = os.getenv("TEMPO_URL", "http://tempo:3200")
_FETCH_CONCURRENCY = 8  # bound parallel trace fetches so we don't overwhelm Tempo

# OTLP span kinds / status may arrive as strings or ints depending on encoding.
_SERVER_KINDS = {"SPAN_KIND_SERVER", 2}
_ERROR_CODES = {"STATUS_CODE_ERROR", 2}


def _service_of_batch(batch: dict) -> str:
    for a in batch.get("resource", {}).get("attributes", []):
        if a.get("key") == "service.name":
            return a.get("value", {}).get("stringValue", "unknown")
    return "unknown"


def _dur_ms(span: dict) -> float:
    return (int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])) / 1e6


def _http_status(span: dict) -> int:
    for a in span.get("attributes", []):
        if a.get("key") == "http.status_code":
            v = a.get("value", {})
            try:
                return int(v.get("intValue") or v.get("stringValue") or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def _is_error(span: dict) -> bool:
    # OTLP status is often unset by instrumentation; fall back to HTTP 5xx.
    if span.get("status", {}).get("code") in _ERROR_CODES:
        return True
    return _http_status(span) >= 500


async def _recent_trace_ids(client: httpx.AsyncClient, lookback_s: int, limit: int) -> list[str]:
    end = int(time.time())
    r = await client.get(
        f"{TEMPO_URL}/api/search",
        # spss=1: at most 1 span-set per trace, so `limit` counts whole traces;
        # Tempo returns most-recent first, so a steady stream of success traffic
        # can't bury recent errors as long as the cap is generous.
        params={"q": "{}", "limit": limit, "spss": 1, "start": end - lookback_s, "end": end},
    )
    r.raise_for_status()
    return [t["traceID"] for t in r.json().get("traces", [])]


async def _fetch_trace(client: httpx.AsyncClient, sem: asyncio.Semaphore, tid: str) -> dict | None:
    async with sem:
        try:
            r = await client.get(f"{TEMPO_URL}/api/traces/{tid}")
            return r.json() if r.status_code == 200 else None
        except Exception:
            return None


async def build_topology(lookback_s: int = 600, max_traces: int = 60) -> nx.DiGraph:
    edges: dict[tuple[str, str], dict] = {}
    nodes: dict[str, dict] = {}

    sem = asyncio.Semaphore(_FETCH_CONCURRENCY)
    async with httpx.AsyncClient(timeout=8.0) as client:
        tids = await _recent_trace_ids(client, lookback_s, max_traces)
        traces = await asyncio.gather(*[_fetch_trace(client, sem, t) for t in tids])

    for tr in traces:
        if not tr:
            continue
        spans_by_id: dict[str, tuple[str, dict]] = {}
        span_list: list[tuple[str, dict]] = []
        for b in tr.get("batches", []):
            svc = _service_of_batch(b)
            for ss in b.get("scopeSpans", []):
                for s in ss.get("spans", []):
                    spans_by_id[s.get("spanId")] = (svc, s)
                    span_list.append((svc, s))

        # Sum of each span's DIRECT children durations, so we can get exclusive
        # (self) time per span: a SERVER span's children are its outbound calls,
        # so self = duration - children = the service's own work (no downstream).
        children_dur: dict[str, float] = {}
        for _, s in span_list:
            pid = s.get("parentSpanId")
            if pid:
                children_dur[pid] = children_dur.get(pid, 0.0) + _dur_ms(s)

        # node stats from inbound (SERVER) spans
        for svc, s in span_list:
            if s.get("kind") in _SERVER_KINDS:
                st = nodes.setdefault(svc, {"requests": 0, "errors": 0, "incl": [], "self": []})
                dur = _dur_ms(s)
                self_t = max(0.0, dur - children_dur.get(s.get("spanId"), 0.0))
                st["requests"] += 1
                st["incl"].append(dur)
                st["self"].append(self_t)
                st["errors"] += int(_is_error(s))

        # edges from parent service -> child service (a real call)
        for svc, s in span_list:
            pid = s.get("parentSpanId")
            if pid and pid in spans_by_id:
                psvc, _ = spans_by_id[pid]
                if psvc != svc:
                    e = edges.setdefault((psvc, svc), {"calls": 0, "errors": 0, "lats": []})
                    e["calls"] += 1
                    e["lats"].append(_dur_ms(s))
                    e["errors"] += int(_is_error(s))

    G = nx.DiGraph()
    for svc, st in nodes.items():
        req = st["requests"] or 1
        G.add_node(
            svc,
            requests=st["requests"],
            error_rate=round(st["errors"] / req, 3),
            avg_latency_ms=_mean(st["incl"]),
            p95_latency_ms=_p95(st["incl"]),       # inclusive p95 (what the user feels)
            self_latency_ms=_p95(st["self"]),      # exclusive p95 (the RCA signal)
        )
    for (src, dst), e in edges.items():
        for n in (src, dst):
            if n not in G:
                G.add_node(n, requests=0, error_rate=0.0, avg_latency_ms=0.0,
                           p95_latency_ms=0.0, self_latency_ms=0.0)
        c = e["calls"] or 1
        G.add_edge(
            src, dst,
            calls=e["calls"],
            error_rate=round(e["errors"] / c, 3),
            avg_latency_ms=_mean(e["lats"]),
            p95_latency_ms=_p95(e["lats"]),
        )
    return G


def _mean(xs: list[float]) -> float:
    return round(sum(xs) / len(xs), 2) if xs else 0.0


def _p95(xs: list[float]) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(0.95 * len(s)))], 2)


def graph_to_dict(G: nx.DiGraph) -> dict:
    return {
        "nodes": [{"id": n, **G.nodes[n]} for n in G.nodes],
        "edges": [{"source": u, "target": v, **G.edges[u, v]} for u, v in G.edges],
        "roots": [n for n in G.nodes if G.in_degree(n) == 0],   # entrypoints (no caller)
        "leaves": [n for n in G.nodes if G.out_degree(n) == 0],  # backends (call nothing)
        "is_dag": nx.is_directed_acyclic_graph(G),
    }
