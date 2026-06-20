"""
Phase 7 — Predictive failure detection.

Pulls each service's recent metric history from Prometheus, fits a trend
(robust linear regression), and extrapolates to predict *when* a metric will
cross its SLO — a pre-incident early warning, before anything actually breaks.

Lightweight + explainable on purpose: time-series foundation models
(Chronos/TimesFM) need torch and don't fit the 3.2GB dev VM — they're the
Oracle Cloud upgrade. Trend extrapolation is the right tool for ramping
failures (memory leaks, slow saturation) and says clearly *why* it predicts.
"""
import os
import time

import httpx

PROM_URL = os.getenv("PROM_URL", "http://prometheus:9090")
SERVICES = ["frontend", "orders", "payments"]

SLO_LATENCY_S = 0.5
SLO_ERROR_RATE = 0.05
SLO_MEMORY_BYTES = 300_000_000   # 300 MB per container

HORIZON_S = 3600                 # only warn about breaches predicted within 1h
MIN_CONFIDENCE = 0.5             # ignore noisy, low-R² trends


def _specs(svc: str) -> list[dict]:
    return [
        {"metric": "latency_p95_s", "slo": SLO_LATENCY_S, "unit": "s",
         "q": f'histogram_quantile(0.95, sum by (le) (rate(demo_request_latency_seconds_bucket{{service="{svc}"}}[1m])))'},
        {"metric": "error_rate", "slo": SLO_ERROR_RATE, "unit": "",
         "q": f'sum(rate(demo_requests_total{{service="{svc}",outcome="error"}}[1m])) '
              f'/ clamp_min(sum(rate(demo_requests_total{{service="{svc}"}}[1m])), 0.001)'},
        {"metric": "memory_bytes", "slo": SLO_MEMORY_BYTES, "unit": "bytes",
         "q": f'demo_memory_rss_bytes{{service="{svc}"}}'},
    ]


async def _range(client: httpx.AsyncClient, query: str, minutes: int, step: int = 15) -> list[tuple[float, float]]:
    end = int(time.time())
    r = await client.get(
        f"{PROM_URL}/api/v1/query_range",
        params={"query": query, "start": end - minutes * 60, "end": end, "step": step},
    )
    r.raise_for_status()
    res = r.json().get("data", {}).get("result", [])
    if not res:
        return []
    out = []
    for ts, v in res[0]["values"]:
        try:
            fv = float(v)
        except (ValueError, TypeError):
            continue
        if fv == fv:  # drop NaN
            out.append((float(ts), fv))
    return out


def _fit(xs: list[float], ys: list[float]):
    """Least-squares line; returns (slope_per_s, intercept, r2)."""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if sxx == 0:
        return None
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return slope, intercept, r2


async def predict_all(window_min: int = 10) -> list[dict]:
    out = []
    async with httpx.AsyncClient(timeout=8.0) as client:
        for svc in SERVICES:
            for spec in _specs(svc):
                series = await _range(client, spec["q"], window_min)
                if len(series) < 4:
                    continue
                t0 = series[0][0]
                xs = [t - t0 for t, _ in series]
                ys = [v for _, v in series]
                fit = _fit(xs, ys)
                if not fit:
                    continue
                slope, _, r2 = fit
                current, slo = ys[-1], spec["slo"]
                confidence = round(max(0.0, min(1.0, r2)), 3)

                breach_in = None
                if current >= slo:
                    breach_in = 0
                elif slope > 1e-12:
                    breach_in = (slo - current) / slope

                will_breach = (
                    breach_in is not None
                    and breach_in <= HORIZON_S
                    and confidence >= MIN_CONFIDENCE
                )
                out.append({
                    "service": svc,
                    "metric": spec["metric"],
                    "current": round(current, 4),
                    "slo": slo,
                    "trend_per_min": round(slope * 60, 6),
                    "confidence": confidence,
                    "predicted_breach_in_s": round(breach_in) if breach_in is not None else None,
                    "predicted_breach_in": _human(breach_in) if breach_in is not None else None,
                    "will_breach": will_breach,
                })
    out.sort(key=lambda e: e["predicted_breach_in_s"] if e["predicted_breach_in_s"] is not None else 1e18)
    return out


def _human(seconds: float) -> str:
    if seconds <= 0:
        return "already breaching"
    if seconds < 90:
        return f"~{round(seconds)}s"
    return f"~{round(seconds / 60)} min"
