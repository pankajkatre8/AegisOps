# AegisOps — Walkthrough & Test Guide

A plain-English tour of what we built, why it matters, and exact commands to test each part.

---

## 1. The big idea (in one paragraph)

Most monitoring tools just **shout when something breaks** ("CPU high!", "errors!") and leave a human to
figure out what, why, and how to fix it. **AegisOps is a self-driving operations brain**: it watches a
running system, figures out the *true* cause of a problem (not just the symptom), tests a fix safely in a
copy before touching production, applies the fix only if it's allowed and proven safe, learns the best
fixes over time, predicts failures before they happen, and even writes the postmortem — and it does all
this for **both your services AND your data pipelines** in one place.

Think **self-driving car, but for IT systems**: it has levels of autonomy (L0–L5), and it *earns* the
right to act on its own.

---

## 2. The two halves of what's running

| | What it is | Role |
|---|---|---|
| **The demo app** (`frontend → orders → payments`) | 3 tiny fake microservices + a fake data pipeline | The **patient** — the system we break on purpose to prove AegisOps works |
| **AegisOps** (the API + engines) | The control plane | The **doctor** — watches, diagnoses, and heals the patient |

Supporting cast: **Prometheus** (metrics), **Tempo** (traces), **Loki** (logs), **Grafana** (viewing),
**OPA** (policy rules), **Ollama** (local AI for explanations), **Redis/Postgres** (state).

Everything is free and runs on your laptop. `make help` lists every command.

---

## 3. Start here (verify it's alive)

```bash
cd ~/Desktop/Personal/AegisOps
make up            # start everything (skip if already running)
make health        # all 3 services should say "up"
```
Open these in your browser:
- **Mission control dashboard** → http://localhost:8000/dashboard
- **Grafana** (raw telemetry) → http://localhost:3000

Keep traffic flowing in a **separate terminal** the whole time you test (so there's live data):
```bash
make load RPS=8    # leave this running; Ctrl-C to stop
```

---

## 4. Test it piece by piece (follow the autonomous loop)

Each step below = one capability. Run the command, read "what you'll see," and you'll understand it.

### Step 1 — Unified telemetry (it can *see*)
**What/why:** Every request is traced end-to-end across all 3 services. This is the raw "senses" — without
it, nothing else works. (Solves the #1 real-world AIOps failure: disconnected logs/metrics/traces.)
```bash
make break S=payments T=latency      # make payments slow (1.2s)
# now open Grafana → Explore → Tempo → Run query → click a slow trace
make heal S=payments
```
**You'll see:** a waterfall showing the request flow `frontend → orders → payments`, with the delay
isolated to `payments`. Click a span → jump to its logs.

### Step 2 — Topology + causal graph (it understands structure)
**What/why:** AegisOps auto-builds the map of "who calls whom" purely from traces — no config.
```bash
make topology                        # JSON: nodes + edges
# or visual: open http://localhost:8000/topology
```
**You'll see:** `frontend → orders → payments`, with `frontend` = entrypoint, `payments` = backend.

### Step 3 — Causal RCA (it finds the *real* cause, not the symptom) ⭐
**What/why:** When something breaks, **every** service on the path looks broken. A naive tool (or a plain
LLM) blames the front door. AegisOps uses **self-latency** + the dependency graph to pinpoint the true
origin. This is the headline differentiator.
```bash
make break S=payments T=latency
# wait ~10s for data, then:
make rca
make heal S=payments
```
**You'll see:** `root cause: payments (latency, confidence 1.0)` — AND a `naive_llm_baseline` that picks a
*symptom* (e.g. `orders`), proving the causal approach is better. Plus a plain-English explanation.

### Step 4 — Digital twin (it tests fixes safely) ⭐
**What/why:** Before touching production, AegisOps clones the broken service chain into throwaway
containers, replays the incident, and checks a fix works there first.
```bash
make break S=payments T=latency
make twin-replay     # clones the chain, reproduces the incident off-prod
make twin-fix        # tests a "restart" fix in the twin -> recovers
make twin-destroy
make heal S=payments
```
**You'll see:** the twin reproduce the slowdown (high p95), then recover after the fix — all without
touching your real services.

### Step 5 — Verifiable remediation + autonomy ladder (it acts safely) ⭐⭐
**What/why:** No fix runs "because the AI said so." Each fix passes a **gauntlet**: blast-radius → policy
(OPA) → twin dry-run → proof artifact → autonomy gate. And autonomy is **earned**: a *new* kind of fix
needs human approval the first time; once it's proven, it auto-runs next time.
```bash
make break S=payments T=latency
# wait ~10s
make remediate                 # 1st time on a fresh action -> status: awaiting_approval
make approve ID=proof-1        # you approve -> it restarts payments -> verifies recovery
# break it again:
make break S=payments T=latency
make remediate                 # now the action is "known" -> status: auto_executed (no human!)
make proofs                    # the audit trail of every decision
make autonomy                  # the L0-L5 ladder; tune with: make set-autonomy ACTION=restart LEVEL=2
```
**You'll see:** the earned-autonomy story — approval required first, fully automatic after. Every action
is logged with its safety proof.

### Step 6 — Chaos + RL (it teaches itself) ⭐
**What/why:** AegisOps runs thousands of simulated failures ("chaos") and **learns** the best remediation
per failure type — zero human labels.
```bash
make learn-train       # runs ~4000 chaos episodes, prints the learning curve
make learn-policy      # the learned policy: latency->scale, error->rollback, etc.
make learn-validate    # confirms the policy is correct
```
**You'll see:** it learns *targeted, low-disruption* fixes that beat a naive "always restart" by ~40%.

### Step 7 — Predictive failure detection (it sees the future)
**What/why:** It forecasts SLO breaches *before* they happen by extrapolating metric trends.
```bash
make break S=payments T=leak                                  # a memory leak (grows over time)
for i in $(seq 30); do curl -s -o /dev/null localhost:8081/; sleep 3; done   # ~90s ramp
make predict
make heal S=payments
```
**You'll see:** e.g. `payments memory will breach in ~39s (confidence 0.99)` — a warning while the service
is *still healthy*.

### Step 8 — Unified data-pipeline healing (the unique part) ⭐⭐
**What/why:** The **same engine** heals data pipelines, not just services. Bad data is traced to the
upstream job that caused it, then quarantined + backfilled — sharing one audit trail with infra fixes.
```bash
make data-run STAGE=clean_orders TYPE=schema   # seed a schema bug in the transform job
make data-diagnose                             # root cause = clean_orders (NOT the downstream symptom)
make data-remediate                            # quarantine + backfill -> recovered
make proofs                                    # see [data] and [infra] fixes in ONE trail
```
**You'll see:** data-quality failures traced through the lineage to the originating job — the same causal
logic as services, applied to data.

### Step 9 — FinOps + GreenOps (it saves money & carbon)
**What/why:** Detects over-provisioned resources and recommends right-sizing — with **cost AND carbon**
savings.
```bash
make finops
```
**You'll see:** `Right-size to save ~$68/mo and ~12.6 kg CO₂/mo` — the demo services use ~0.3% CPU / 17%
memory of what they're allocated.

### Step 10 — Autonomous postmortems + mission control
**What/why:** It writes a blameless postmortem from the audit trail, and shows everything on one screen.
```bash
make postmortem        # LLM-written postmortem of the latest incident (~40s on CPU)
make dashboard         # opens http://localhost:8000/dashboard
```

---

## 5. The grand finale — watch the whole loop in one command

```bash
make demo
```
This runs end-to-end: **inject incident → causal RCA → verifiable remediation → autonomous postmortem**,
printing each stage. This is the 60-second story of the entire system.

For a great dashboard screenshot, run `make demo` (or `make break S=payments T=latency` + traffic) so an
incident is actively lit up, then open http://localhost:8000/dashboard.

---

## 6. How it works under the hood (the flow)

```
You break a service  ─►  traces/metrics flow in (OpenTelemetry, Prometheus)
                     ─►  AegisOps builds the dependency graph (NetworkX)
                     ─►  Causal RCA finds the true root cause (self-latency)
                     ─►  Digital twin reproduces it + tests the fix safely
                     ─►  Gauntlet: blast-radius + OPA policy + proof + autonomy gate
                     ─►  Actor applies the fix (or asks you) and verifies recovery
                     ─►  RL learns which fix works best; predictor forecasts the next breach
                     ─►  Postmortem written from the proof trail
        (same pipeline also heals DATA via lineage + quality checks)
```

Every fault type: `latency`, `error`, `crash`, `leak`. Every service: `frontend`, `orders`, `payments`.
Reset anything with `make heal S=<service>`.
