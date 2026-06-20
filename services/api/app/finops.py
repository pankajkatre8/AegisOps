"""
Phase 9 — FinOps + GreenOps.

Compares each service's ACTUAL resource usage (from Prometheus) against its
ALLOCATION, flags over-provisioning, and recommends right-sizing — quantifying
both the monthly cost saving (FinOps) and the carbon saving (GreenOps). Adds a
carbon-aware scheduling suggestion for deferrable workloads.

Lightweight + transparent: all cost/power/grid assumptions are explicit so the
numbers are auditable rather than a black box.
"""
import os

import httpx

PROM_URL = os.getenv("PROM_URL", "http://prometheus:9090")
SERVICES = ["frontend", "orders", "payments"]

# what each service is allocated (in prod this comes from k8s requests/limits)
ALLOC = {s: {"vcpu": 1.0, "mem_gb": 0.5} for s in SERVICES}

# --- explicit, auditable assumptions ---
COST_VCPU_MO = 24.0      # $/vCPU/month  (~cloud on-demand)
COST_GB_MO = 3.0         # $/GB-RAM/month
W_VCPU = 15.0            # watts per fully-used vCPU
W_GB = 0.4              # watts per GB RAM
GRID_KG_PER_KWH = 0.42   # global avg grid carbon intensity
HOURS_MO = 730
HEADROOM = 1.5           # right-size to 1.5x observed usage
MIN_VCPU = 0.1
MIN_GB = 0.0625


async def _q(client: httpx.AsyncClient, query: str) -> float:
    r = await client.get(f"{PROM_URL}/api/v1/query", params={"query": query})
    r.raise_for_status()
    res = r.json()["data"]["result"]
    return float(res[0]["value"][1]) if res else 0.0


def _cost(vcpu: float, mem_gb: float) -> float:
    return vcpu * COST_VCPU_MO + mem_gb * COST_GB_MO


def _carbon(vcpu: float, mem_gb: float) -> float:
    watts = vcpu * W_VCPU + mem_gb * W_GB
    return (watts * HOURS_MO / 1000.0) * GRID_KG_PER_KWH   # kg CO2 / month


async def analyze() -> dict:
    rows = []
    tot = {"cur_cost": 0.0, "opt_cost": 0.0, "cur_co2": 0.0, "opt_co2": 0.0}

    async with httpx.AsyncClient(timeout=8.0) as client:
        for s in SERVICES:
            used_cpu = await _q(client, f'rate(demo_cpu_seconds_total{{service="{s}"}}[3m])')
            used_mem_gb = await _q(client, f'demo_memory_rss_bytes{{service="{s}"}}') / 1e9
            alloc = ALLOC[s]

            rec_cpu = max(MIN_VCPU, round(used_cpu * HEADROOM, 2))
            rec_mem = max(MIN_GB, round(used_mem_gb * HEADROOM, 3))

            cur_cost, opt_cost = _cost(**alloc), _cost(rec_cpu, rec_mem)
            cur_co2, opt_co2 = _carbon(**alloc), _carbon(rec_cpu, rec_mem)
            over = used_cpu < alloc["vcpu"] * 0.5 and used_mem_gb < alloc["mem_gb"] * 0.5

            rows.append({
                "service": s,
                "allocated": alloc,
                "used": {"vcpu": round(used_cpu, 3), "mem_gb": round(used_mem_gb, 3)},
                "utilization": {
                    "cpu_pct": round(100 * used_cpu / alloc["vcpu"], 1),
                    "mem_pct": round(100 * used_mem_gb / alloc["mem_gb"], 1),
                },
                "recommended": {"vcpu": rec_cpu, "mem_gb": rec_mem},
                "monthly_cost_usd": {"current": round(cur_cost, 2), "optimized": round(opt_cost, 2),
                                     "savings": round(cur_cost - opt_cost, 2)},
                "monthly_co2_kg": {"current": round(cur_co2, 2), "optimized": round(opt_co2, 2),
                                   "savings": round(cur_co2 - opt_co2, 2)},
                "verdict": "over-provisioned" if over else "ok",
            })
            tot["cur_cost"] += cur_cost; tot["opt_cost"] += opt_cost
            tot["cur_co2"] += cur_co2; tot["opt_co2"] += opt_co2

    cost_savings = round(tot["cur_cost"] - tot["opt_cost"], 2)
    co2_savings = round(tot["cur_co2"] - tot["opt_co2"], 2)
    return {
        "services": rows,
        "totals": {
            "monthly_cost_usd": {"current": round(tot["cur_cost"], 2),
                                 "optimized": round(tot["opt_cost"], 2), "savings": cost_savings},
            "monthly_co2_kg": {"current": round(tot["cur_co2"], 2),
                               "optimized": round(tot["opt_co2"], 2), "savings": co2_savings},
        },
        "headline": f"Right-size to save ~${cost_savings}/mo and ~{co2_savings} kg CO2/mo",
        "greenops": {
            "suggestion": "Schedule deferrable workloads (data backfills, RL training, chaos runs) "
                          "during low-carbon-intensity windows; right-sizing above already cuts "
                          f"~{co2_savings} kg CO2/mo.",
        },
        "assumptions": {
            "cost_vcpu_month_usd": COST_VCPU_MO, "cost_gb_month_usd": COST_GB_MO,
            "watts_per_vcpu": W_VCPU, "grid_kg_per_kwh": GRID_KG_PER_KWH, "headroom": HEADROOM,
        },
    }
