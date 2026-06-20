"""
AegisOps demo data pipeline — the fragile data-ops target.

A tiny extract -> transform -> load job over CSV. Supports a seedable
data-quality bug (schema drift / null injection / volume drop) so the
data-ops pillar (Phase 8) has something real to detect and heal.

Usage:
  python pipeline.py                 # healthy run
  python pipeline.py --bug schema    # rename a column (schema drift)
  python pipeline.py --bug nulls     # inject nulls into a required field
  python pipeline.py --bug volume    # drop 90% of rows (freshness/volume anomaly)
"""
import argparse
import csv
import io
import random

REQUIRED_COLUMNS = ["order_id", "customer_id", "amount", "currency"]


def extract(n: int = 1000) -> list[dict]:
    rows = []
    for i in range(n):
        rows.append({
            "order_id": i,
            "customer_id": random.randint(1, 200),
            "amount": round(random.uniform(5, 500), 2),
            "currency": "USD",
        })
    return rows


def transform(rows: list[dict], bug: str | None) -> list[dict]:
    if bug == "schema":
        # rename amount -> amt (downstream expects "amount")
        rows = [{**{k: v for k, v in r.items() if k != "amount"}, "amt": r["amount"]} for r in rows]
    elif bug == "nulls":
        for r in rows:
            if random.random() < 0.3:
                r["customer_id"] = None
    elif bug == "volume":
        rows = rows[: max(1, len(rows) // 10)]
    return rows


def validate(rows: list[dict]) -> list[str]:
    """Minimal built-in checks (Great Expectations replaces this in Phase 8)."""
    problems = []
    if not rows:
        return ["no rows produced"]
    cols = set(rows[0].keys())
    missing = [c for c in REQUIRED_COLUMNS if c not in cols]
    if missing:
        problems.append(f"schema drift: missing columns {missing}")
    null_customer = sum(1 for r in rows if r.get("customer_id") is None)
    if null_customer:
        problems.append(f"data quality: {null_customer} null customer_id")
    if len(rows) < 500:
        problems.append(f"volume anomaly: only {len(rows)} rows (expected ~1000)")
    return problems


def load(rows: list[dict]) -> str:
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return buf.getvalue()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bug", choices=["schema", "nulls", "volume"], default=None)
    args = ap.parse_args()

    rows = transform(extract(), args.bug)
    problems = validate(rows)
    load(rows)

    print(f"pipeline run: {len(rows)} rows, bug={args.bug or 'none'}")
    if problems:
        print("DATA INCIDENT DETECTED:")
        for p in problems:
            print(f"  - {p}")
        raise SystemExit(1)
    print("OK: all data-quality checks passed")


if __name__ == "__main__":
    main()
