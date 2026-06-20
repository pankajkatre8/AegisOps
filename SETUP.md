# AegisOps — Setup on a fresh machine

Complete steps to clone and run AegisOps from scratch. Tested on Linux (Docker Desktop); notes for
macOS/Windows included.

---

## 0. Prerequisites

Install these first:

| Tool | Why | Check |
|---|---|---|
| **Docker** + Compose plugin (Docker Desktop) | runs the whole stack | `docker --version` · `docker compose version` |
| **make** | the command shortcuts | `make --version` |
| **python3** | helper output in `make` targets | `python3 --version` |
| **curl** | API calls | `curl --version` |
| **Ollama** *(optional but recommended)* | the local LLM for explanations + postmortems | `ollama --version` |
| **git** | clone the repo | `git --version` |

> Everything is free/open-source. Without Ollama the system still runs — it just shows templated text
> instead of LLM-written explanations/postmortems.

---

## 1. Get the code

If you haven't pushed it to GitHub yet, do that **from the original machine first**:
```bash
cd ~/Desktop/Personal/AegisOps
git init && git add -A && git commit -m "AegisOps: autonomous self-healing control plane"
git branch -M main
git remote add origin https://github.com/<your-username>/aegisops.git
git push -u origin main
```

Then on the **new machine**:
```bash
git clone https://github.com/<your-username>/aegisops.git
cd aegisops
```

---

## 2. One-time configuration (important — these are the gotchas)

### 2a. Give Docker enough memory
The stack is ~14 containers. On **Docker Desktop**: Settings → Resources → **Memory ≥ 6 GB** (8 GB is
comfy), then Apply & Restart. Too little memory makes Tempo/Prometheus get OOM-killed.

### 2b. Make Ollama reachable from containers *(only if you want the LLM features)*
Pull the model and make Ollama listen on all interfaces (by default it only listens on `127.0.0.1`,
which containers can't reach):

```bash
ollama pull llama3.2:1b        # the narrator model (~1.3 GB, fast on CPU)
```

**Linux (systemd user service):**
```bash
mkdir -p ~/.config/systemd/user/ollama.service.d
printf '[Service]\nEnvironment="OLLAMA_HOST=0.0.0.0:11434"\n' > ~/.config/systemd/user/ollama.service.d/override.conf
systemctl --user daemon-reload && systemctl --user restart ollama
```
**Linux (if you start it manually):** `OLLAMA_HOST=0.0.0.0 ollama serve`
**macOS:** `launchctl setenv OLLAMA_HOST 0.0.0.0` then restart the Ollama app.
**Windows:** set a system env var `OLLAMA_HOST=0.0.0.0`, then restart Ollama.

> The compose file already maps `host.docker.internal` for the API container, so once Ollama listens on
> `0.0.0.0` it's reachable. To skip LLM features entirely, do nothing here — it degrades gracefully.

### 2c. Port notes
The compose already avoids the two common clashes: host **Redis** is remapped to `6380`, and **Postgres**
isn't published to the host at all. The other ports it uses: `8000` (API), `8081–8083` (demo services),
`3000` (Grafana), `9090` (Prometheus), `3100` (Loki), `3200` (Tempo), `4317/4318` (OTel), `8084`
(cAdvisor), `8181` (OPA), `9092` (Redpanda). If any are taken, stop the conflicting app or edit the
`ports:` lines in `docker-compose.yml`.

---

## 3. Run it

```bash
# start the Docker daemon first if it isn't running:
#   Linux:  sudo systemctl start docker      (or just open Docker Desktop)
make up          # builds images + starts everything (first run ~2-4 min)
make health      # all 3 demo services should report "up"
```

Open in your browser:
- **Dashboard (mission control)** → http://localhost:8000/dashboard
- **Grafana** (traces/logs/metrics) → http://localhost:3000
- **Demo app frontend** → http://localhost:8081/

---

## 4. First run — see it work

```bash
# keep traffic flowing in a separate terminal (leave it running):
make load RPS=8

# in another terminal — the full autonomous loop in one command:
make demo

# train the self-learning policy (fills the RL panel on the dashboard):
make learn-train
```

Then try the headline differentiator:
```bash
make break S=payments T=latency     # inject a fault
sleep 10
make rca                            # causal engine finds the REAL cause; naive LLM picks a symptom
make heal S=payments
```

`make help` lists every command. Full tour: see **WALKTHROUGH.md**.

---

## 5. Stopping / resetting

```bash
make down        # stop everything (keeps data)
make clean       # stop + wipe volumes (full reset)
```

---

## 6. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| A container shows `Exited (137)` | out of memory (OOM) | raise Docker memory to ≥6 GB (step 2a); `docker compose up -d` to restart it |
| `make up` fails: "port already in use" | another app owns a port | stop it, or edit that `ports:` line in `docker-compose.yml` |
| RCA/postmortem shows templated text, not LLM prose | Ollama not reachable | do step 2b (bind `0.0.0.0`, pull `llama3.2:1b`) |
| Dashboard topology empty / "no traffic" | no requests flowing | run `make load RPS=8` |
| `docker compose` not found | old Docker | install the Compose v2 plugin (or Docker Desktop) |
| API can't reach Tempo (500s) after heavy use | Tempo OOM on a small VM | it self-heals (restart policy); or raise Docker memory |

---

## What you need vs what's bundled
- **Bundled in the repo:** all code, the dashboard, configs, the demo app + data pipeline, Makefile.
- **Pulled at build time:** Docker images (Postgres, Grafana, Tempo, etc.) — automatic on `make up`.
- **You provide:** Docker, Ollama + the `llama3.2:1b` model (for LLM features). No secrets or API keys.
