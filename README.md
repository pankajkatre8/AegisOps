# AegisOps

A self-healing control plane that unifies **infrastructure ops** and **data-pipeline ops** — where
every autonomous action is causally reasoned, simulated in a digital twin, proof-verified, and
policy-governed, and the system trains itself by safely breaking itself.

> **Status: ✅ All 10 phases complete.** AegisOps is a working self-healing control plane unifying
> infrastructure and data-pipeline operations — causal RCA, digital-twin validation, verifiable
> earned-autonomy remediation, chaos-trained RL, predictive failure detection, FinOps/GreenOps, and
> autonomous postmortems. Mission control: **http://localhost:8000/dashboard**.

---

## Quick start (local, $0)

Prerequisites: **Docker** (with the `docker compose` plugin), `make`, `python3`, `curl`.

```bash
# 1. Start the Docker daemon first (e.g. `sudo systemctl start docker`)
make up            # build + start the whole stack
make health        # see health of all monitored services
make load RPS=8    # generate live traffic (new terminal; ctrl-C to stop)
```

Open:
- **Frontend** (the demo app)  → http://localhost:8081/
- **AegisOps API**             → http://localhost:8000/health
- **Grafana** (dashboards)     → http://localhost:3000  (anonymous admin access)
- **Prometheus**               → http://localhost:9090
- **Traces**                   → Grafana → Explore → **Tempo**
- **Logs**                     → Grafana → Explore → **Loki**
- **Live topology map**        → http://localhost:8000/topology

### Break something, then heal it
```bash
make break S=payments T=latency   # inject 1.2s latency into payments
make health                       # watch it ripple up the chain in Grafana
make heal  S=payments             # clear the fault
```
Fault types: `latency`, `error`, `crash`, `leak`. Services: `frontend`, `orders`, `payments`.

### Data-pipeline demo
```bash
make pipeline                 # healthy run — all data-quality checks pass
make pipeline-bug BUG=schema  # seed schema drift (also: nulls, volume)
```

`make` with no args lists every command.

---

## What's running

```
demo-frontend ──▶ demo-orders ──▶ demo-payments      (the fragile target chain)
      │  (OTLP traces+logs)              │
      └──────────────▶ OTel Collector ──┼──▶ Tempo  (traces)
      │                                  └──▶ Loki   (logs)
      └──── /metrics ──▶ Prometheus ◀──── cAdvisor (container CPU/mem/net)
                              │
                         Grafana  ──▶ metrics + traces + logs correlated in one place

AegisOps API ──▶ watches health + drives fault injection across the chain
Postgres · Redis · Redpanda ──▶ core infrastructure for later phases
```

| Component | Tech (all free / OSS) | Role |
|---|---|---|
| Demo services | FastAPI + OpenTelemetry | Target system; emits traces + logs, injectable faults |
| Demo pipeline | Python | Data-ops target with seedable data bugs |
| Control plane | FastAPI | Sees and pokes the target (brain skeleton) |
| Topology engine | NetworkX (in API) | Auto-discovers the dependency + causal graph from traces |
| Causal RCA | self-latency + graph reasoning | Finds the true root cause, not the symptom |
| LLM narrator | Ollama llama3.2:1b (local) | Explains the verdict in plain English (never decides) |
| Digital twin | ephemeral Docker clone | Reproduces the incident & validates fixes off-prod |
| Policy engine | Open Policy Agent (OPA) | Policy-as-code: allow / require-approval decisions |
| Remediation | blast-radius + autonomy ladder + actor | Verifiable, proof-carrying, earned-autonomy fixes |
| RL policy | contextual bandit + twin simulator | Self-learns best remediation per incident (chaos-trained) |
| Predictor | trend extrapolation on Prometheus | Forecasts SLO breaches before they happen |
| Data-ops | DQ checks + lineage RCA (NetworkX) | Heals data pipelines; shares the infra audit trail |
| FinOps/GreenOps | utilization analysis | Right-sizing recommendations with cost + carbon savings |
| Postmortems | Ollama llama3.2:1b | Blameless postmortems generated from the audit trail |
| Mission control | self-contained HTML | One-glance dashboard of the whole system |
| Telemetry pipeline | OpenTelemetry Collector | Single ingestion point (fixes the data-silo gap) |
| Traces | Grafana Tempo | Distributed traces (foundation for the causal graph) |
| Logs | Grafana Loki | Logs, correlated to traces by trace_id |
| Metrics | Prometheus + cAdvisor | App metrics + container-level (CPU/mem/net/FS) signals |
| Dashboards | Grafana | Unified metrics + traces + logs view |
| Infra | Postgres, Redis, Redpanda | State, cache, event stream for later phases |

### See unified telemetry in action
```bash
make load RPS=8                 # generate traffic (new terminal)
make break S=payments T=latency # inject latency deep in the chain
```
Then in **Grafana → Explore**:
- **Tempo** → run a search → open a slow trace → see the `frontend → orders → payments` span tree with the
  1.2 s delay isolated to `payments`. Click a span → **"Logs for this span"** jumps to the correlated Loki logs.
- **Prometheus** → compare app p95 latency with cAdvisor container CPU/memory for the same window.

> **eBPF note:** true kernel-level eBPF (Tetragon/Pixie) is a Kubernetes/privileged-host model and lands
> with the **k3s migration in Phase 4**. On local Docker, cAdvisor provides the low-level container signals.

### See the topology + causal graph (Phase 2)
The dependency graph is discovered automatically from traces — no config.
```bash
make load RPS=8                  # keep traffic flowing
make topology                    # print the discovered graph as JSON
```
Open the **live map → http://localhost:8000/topology**. Toggle between:
- **Dependency** view — `frontend → orders → payments` (who calls whom).
- **Causal** view — the *reversed* graph (`payments → orders → frontend`): how a backend failure
  propagates up to the user. This is the structure Phase 3's root-cause analysis will walk.

Inject a fault and watch nodes turn red/yellow:
```bash
make break S=payments T=error    # payments node + upstream edges go red
make break S=payments T=latency  # payments goes yellow (slow)
make heal  S=payments
```
API: `GET /api/v1/topology` (dependency) · `GET /api/v1/causal` (propagation skeleton). Both accept
`?lookback_s=` and `?max_traces=`.

### Causal RCA (Phase 3)
When all services on a path look broken, AegisOps finds the *true* root cause instead of the symptom:
- **Latency**: compares each service's **self** latency (its own work, p95, computed per-span) vs its
  inclusive latency. A symptom has high inclusive but low self (it's just waiting downstream).
- **Errors**: the root cause is the anomalous service whose dependencies are all healthy.
- The LLM (**Ollama `llama3.2:1b`**, local & free) only **narrates** the verdict — it never decides.

```bash
make break S=payments T=latency          # inject 1.2s latency in payments
for i in $(seq 30); do curl -s -o /dev/null localhost:8081/ & done; wait   # drive traffic
make rca                                 # diagnose (causal verdict + naive-LLM baseline + narrative)
make heal S=payments
```
Typical result: causal engine → **payments (confidence 1.0)**, while the **naive-LLM baseline picks a
symptom** (e.g. `orders`/`frontend`) — that contrast is the whole point.

API: `GET /api/v1/rca?narrate=true&compare=true&lookback_s=150`. Use a **shorter `lookback_s`** (60–150s)
while an incident is active so the window reflects current state (p95 over a long window can blend two
separate incidents).

> **Note:** the LLM runs on CPU (~7 tok/s for the 1B model), so a narrated RCA takes ~15-40s. The causal
> verdict itself is instant — narration is best-effort and falls back to a template if the LLM is slow/down.

### Digital Twin (Phase 4)
AegisOps clones the affected chain into throwaway `twin-*` containers, replays the diagnosed incident
into them, and validates a fix there — never touching production.
```bash
make break S=payments T=latency
for i in $(seq 25); do curl -s -o /dev/null localhost:8081/ & done; wait
make twin-replay      # clone chain + replay the incident -> twin reproduces it (high p95)
make twin-fix         # test a 'restart' remediation in the twin -> recovers (low p95)
make twin-destroy     # tear it down
make heal S=payments
```
API: `POST /api/v1/twin/replay` (derives the fault from causal RCA, or pass `?service=&type=&latency_ms=`)
· `POST /api/v1/twin/test-fix` · `GET /api/v1/twin/status` · `DELETE /api/v1/twin`.

> **k3s + real eBPF note:** the production-grade twin (k3s namespace + eBPF) needs more RAM than the
> ~3.2GB Docker Desktop VM allows, so locally the twin uses ephemeral Docker containers. The k3s/eBPF
> version lands on the 24GB Oracle Cloud box during deployment. The twin needs the Docker socket
> (`/var/run/docker.sock`) mounted into the API — **dev-only**; production uses the k8s API with RBAC.

### Verifiable Remediation + Autonomy Ladder (Phase 5)
No fix runs "because the model said so." Each proposed remediation passes a gauntlet:
1. **Blast-radius** — how many services depend on the target? (graph)
2. **Twin dry-run** — replay the incident + apply the fix in the twin; reject if it doesn't recover.
3. **Policy-as-code** — [Open Policy Agent](policies/remediation.rego) decides `allow` / `require_approval`.
4. **Autonomy Ladder (L0→L5)** — autonomy is **earned per action**: a *novel* action needs approval even
   at L3; once it succeeds it becomes *known* and auto-executes next time.
5. **Proof-carrying action** — every decision is stored as a machine-readable audit record.

```bash
make break S=payments T=latency
for i in $(seq 25); do curl -s -o /dev/null localhost:8081/ & done; wait
make remediate          # 1st time: status=awaiting_approval (novel action)
make approve ID=proof-1 # human approves -> restarts prod -> verifies recovery
# ...cause the incident again...
make remediate          # 2nd time: status=auto_executed (action now known)
make proofs             # audit trail
make autonomy           # show the ladder; tune with: make set-autonomy ACTION=restart LEVEL=2
```
API: `POST /api/v1/remediate` · `POST /api/v1/remediate/approve?proof_id=` · `GET /api/v1/proofs` ·
`GET/PUT /api/v1/autonomy`. Policy engine: **OPA** (`opa` service, Rego in `policies/`).

### Chaos-as-Curriculum + RL (Phase 6)
AegisOps trains its own remediation policy by **breaking itself** — no human labels.
- A fast **twin simulator** models how each fault responds to each remediation (and its disruption cost).
- A **contextual-bandit RL agent** runs thousands of chaos episodes and learns the best fix per fault type.
- It discovers **targeted, low-disruption** fixes (e.g. *scale* for latency, *rollback* for errors) instead
  of blunt restarts — beating an always-restart baseline by ~40% on reward while keeping the ~96% heal rate.
- The learned recommendation + confidence feed back into the Phase-5 remediation proof.

```bash
make learn-train       # run chaos episodes -> learning curve + learned policy
make learn-policy      # best remediation per fault type, with Q-values + confidence
make learn-validate    # confirm the learned policy is correct
```
Learned policy example: `latency→scale`, `error→rollback`, `leak→restart`, `crash→restart`.
API: `POST /api/v1/learn/train?episodes=` · `GET /api/v1/learn/policy` · `POST /api/v1/learn/validate`.

> **Why a simulator?** Training against the *real* twin would take hours (each episode spins containers)
> and heavy RL frameworks (Ray RLlib) won't fit the 3.2GB VM. This is the standard **sim-to-real** pattern:
> learn fast in simulation, validate the policy against the real twin.

### Predictive Failure Detection (Phase 7)
AegisOps forecasts SLO breaches *before* they happen by fitting a trend to each service's recent metric
history (from Prometheus) and extrapolating to the SLO threshold.
```bash
make break S=payments T=leak                                  # memory leak (ramps over time)
for i in $(seq 30); do curl -s -o /dev/null localhost:8081/; sleep 3; done   # let it ramp
make predict                                                  # forecast upcoming breaches
make heal S=payments                                          # clears the leak
```
Example: `payments/memory: current 238MB (SLO 300MB) → BREACH ~39s (confidence 0.99)` — a pre-incident
warning while the service is still healthy. API: `GET /api/v1/predict?window_min=`.

> **Foundation models** (Chronos/TimesFM) would sharpen forecasts but need torch + GBs — the Oracle Cloud
> upgrade. On the dev VM, robust trend extrapolation handles ramping failures (leaks, saturation) well.

### Unified Data-Pipeline Healing (Phase 8)
The same detect → diagnose → remediate engine, applied to **data** instead of services. A pipeline is a
lineage DAG of datasets (`raw_orders → clean_orders → daily_revenue`); each dataset has quality checks
(schema / volume / nulls / freshness). A bad dataset is causal-traced to the **upstream job** that caused
it, then quarantined and backfilled — and the proof lands in the **same audit trail** as infra fixes.
```bash
make data-run                                   # healthy run (all checks pass)
make data-run STAGE=clean_orders TYPE=schema    # seed a schema bug in the transform job
make data-diagnose                              # root cause = clean_orders (not the downstream symptom)
make data-remediate                             # quarantine + backfill -> recovered
make proofs                                     # see [data] + [infra] proofs together
```
Causal RCA correctly handles propagation: a bug in `ingest_orders` traces to `raw_orders` even though all
three datasets fail. API: `POST /api/v1/data/run?stage=&type=` · `GET /api/v1/data/lineage` ·
`GET /api/v1/data/diagnose` · `POST /api/v1/data/remediate`.

> **Real tools** (Great Expectations for checks, OpenLineage + Marquez for lineage) are the Oracle Cloud
> upgrade; the concepts are implemented directly here so it runs on the dev VM.

### FinOps + GreenOps (Phase 9)
AegisOps compares each service's actual usage (CPU + memory, from Prometheus) against its allocation,
flags over-provisioning, and recommends right-sizing — quantifying **cost** and **carbon** savings.
```bash
make finops
```
Example: `Right-size to save ~$68/mo and ~12.6 kg CO2/mo` — the demo services use ~0.3% CPU / 17% memory
of their allocation. All cost/power/grid assumptions are returned in the response for auditability, plus a
GreenOps tip to schedule deferrable jobs in low-carbon windows. API: `GET /api/v1/finops`.

### Autonomous Postmortems + Mission Control (Phase 10)
AegisOps generates a **blameless postmortem** from any proof in the audit trail — the LLM writes the
narrative, every fact comes from the proof (causal root cause, twin dry-run, policy, autonomy, verification).
A **mission-control dashboard** shows the whole system at a glance, and one command runs the full loop.
```bash
make dashboard       # open http://localhost:8000/dashboard (services, incident, predictions, FinOps, RL, audit trail)
make demo            # end-to-end: incident -> causal RCA -> verifiable remediation -> postmortem
make postmortem      # generate a postmortem from the latest incident
```
API: `POST /api/v1/postmortem?proof_id=` · `GET /api/v1/overview` · `GET /dashboard`.

---

## Roadmap

- [x] **Phase 0** — Foundation: runnable target system, control-plane skeleton, observability
- [x] **Phase 1** — Unified telemetry: OpenTelemetry traces + logs, cAdvisor signals, correlated in Grafana (eBPF deferred to k3s @ Phase 4)
- [x] **Phase 2** — Topology + causal graph: dependency graph auto-discovered from traces (NetworkX), live map, reversed causal skeleton for RCA
- [x] **Phase 3** — Causal RCA (self-latency + dependency reasoning) + local LLM narrator; beats naive-LLM RCA, verified on latency & error faults
- [x] **Phase 4** — Digital twin: ephemeral Docker clone of the chain, replays the incident & validates fixes off-prod (k3s+eBPF deferred to Oracle Cloud)
- [x] **Phase 5** — Verifiable remediation: blast-radius + OPA policy + twin dry-run + proof artifacts + Autonomy Ladder (earned per action); actor restarts prod, verified end-to-end
- [x] **Phase 6** — Chaos-as-curriculum + RL: contextual-bandit agent self-trains on chaos, learns targeted fixes, beats always-restart baseline by ~40% reward (sim-to-real; Ray deferred)
- [x] **Phase 7** — Predictive failure detection: trend-extrapolation forecaster predicts SLO breaches pre-incident (verified: memory-leak breach predicted ~39s out, conf 0.99); foundation models deferred to Oracle Cloud
- [x] **Phase 8** — Unified data-pipeline healing: DQ checks + causal RCA over data lineage + quarantine/backfill, sharing one audit trail with infra (GE/OpenLineage deferred to Oracle Cloud)
- [x] **Phase 9** — FinOps + GreenOps: detects over-provisioning from real utilization, recommends right-sizing, quantifies cost + carbon savings (verified: ~$68/mo + ~12.6 kg CO2/mo on the demo)
- [x] **Phase 10** — Autonomous postmortems (LLM from the proof trail) + mission-control dashboard + end-to-end `make demo`
- [ ] **Phase 10** — Postmortems, polish, write-up

Full design: `AegisOps_Blueprint_v2.md` · Full build manual: `AegisOps_Implementation_Plan.md`
(both in `~/Downloads`).
