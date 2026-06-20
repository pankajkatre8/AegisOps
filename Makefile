.DEFAULT_GOAL := help
SHELL := /bin/bash
API := http://localhost:8000

.PHONY: help up down logs ps build rebuild health load break heal pipeline pipeline-bug clean

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

up: ## Start the whole stack
	docker compose up -d --build
	@echo ""
	@echo "  API        -> http://localhost:8000/health"
	@echo "  Frontend   -> http://localhost:8081/"
	@echo "  Grafana    -> http://localhost:3000  (anonymous admin)"
	@echo "  Prometheus -> http://localhost:9090"
	@echo "  Traces     -> Grafana > Explore > Tempo"
	@echo "  Logs       -> Grafana > Explore > Loki"

down: ## Stop the stack (keep volumes)
	docker compose down

clean: ## Stop and remove volumes (full reset)
	docker compose down -v

ps: ## Show running containers
	docker compose ps

logs: ## Tail logs (use: make logs S=api)
	docker compose logs -f $(S)

build: ## Build images
	docker compose build

rebuild: ## Rebuild images without cache
	docker compose build --no-cache

health: ## Show health of all monitored services via the API
	@curl -s $(API)/api/v1/services | python3 -m json.tool

topology: ## Print the discovered dependency graph (JSON)
	@curl -s $(API)/api/v1/topology | python3 -m json.tool

rca: ## Run causal root-cause analysis on the current incident (LOOKBACK=secs)
	@curl -s --max-time 120 "$(API)/api/v1/rca?compare=true&narrate=true&lookback_s=$(or $(LOOKBACK),150)" | python3 -m json.tool

twin-replay: ## Clone the chain + replay the current incident into a sandbox
	@curl -s --max-time 60 -X POST "$(API)/api/v1/twin/replay?lookback_s=$(or $(LOOKBACK),150)" | python3 -m json.tool

twin-fix: ## Test a remediation in the twin (should recover)
	@curl -s --max-time 60 -X POST "$(API)/api/v1/twin/test-fix" | python3 -m json.tool

twin-status: ## Show twin containers
	@curl -s $(API)/api/v1/twin/status | python3 -m json.tool

twin-destroy: ## Tear down the twin
	@curl -s -X DELETE $(API)/api/v1/twin | python3 -m json.tool

remediate: ## Run the full remediation gauntlet on the current incident
	@curl -s --max-time 120 -X POST "$(API)/api/v1/remediate?lookback_s=$(or $(LOOKBACK),150)" | python3 -m json.tool

approve: ## Approve a pending remediation (ID=proof-N)
	@curl -s --max-time 60 -X POST "$(API)/api/v1/remediate/approve?proof_id=$(ID)" | python3 -m json.tool

proofs: ## Show the remediation audit trail
	@curl -s $(API)/api/v1/proofs | python3 -m json.tool

autonomy: ## Show the autonomy ladder config
	@curl -s $(API)/api/v1/autonomy | python3 -m json.tool

set-autonomy: ## Set autonomy level (ACTION=restart LEVEL=2)
	@curl -s -X PUT "$(API)/api/v1/autonomy?action=$(ACTION)&level=$(LEVEL)" | python3 -m json.tool

learn-train: ## Self-train the remediation policy via chaos (EPISODES=4000)
	@curl -s --max-time 30 -X POST "$(API)/api/v1/learn/train?episodes=$(or $(EPISODES),4000)" | python3 -m json.tool

learn-policy: ## Show the learned remediation policy
	@curl -s $(API)/api/v1/learn/policy | python3 -m json.tool

learn-validate: ## Validate the learned policy is correct
	@curl -s -X POST $(API)/api/v1/learn/validate | python3 -m json.tool

predict: ## Forecast upcoming SLO breaches
	@curl -s $(API)/api/v1/predict | python3 -m json.tool

data-run: ## Run the data pipeline; seed a bug with STAGE= TYPE= (schema|nulls|volume)
	@curl -s -X POST "$(API)/api/v1/data/run?stage=$(STAGE)&type=$(TYPE)" | python3 -m json.tool

data-diagnose: ## Causal RCA over the last data-pipeline run
	@curl -s $(API)/api/v1/data/diagnose | python3 -m json.tool

data-remediate: ## Quarantine + backfill the bad data
	@curl -s -X POST $(API)/api/v1/data/remediate | python3 -m json.tool

finops: ## Cost + carbon analysis with right-sizing recommendations
	@curl -s $(API)/api/v1/finops | python3 -m json.tool

postmortem: ## Generate a postmortem from the latest incident (ID=proof-N optional)
	@curl -s --max-time 160 -X POST "$(API)/api/v1/postmortem?proof_id=$(ID)" | python3 -c "import sys,json;print(json.load(sys.stdin).get('postmortem','(none)'))"

overview: ## Aggregated system snapshot (JSON)
	@curl -s $(API)/api/v1/overview | python3 -m json.tool

dashboard: ## Open the mission-control dashboard
	@echo "Mission control -> http://localhost:8000/dashboard"
	@command -v xdg-open >/dev/null && xdg-open http://localhost:8000/dashboard || true

demo: ## End-to-end demo: incident -> RCA -> twin -> remediate -> postmortem
	@echo "1) injecting latency fault on payments + driving traffic..."
	@curl -s -X POST $(API)/api/v1/services/payments/fault -H 'content-type: application/json' -d '{"type":"latency","rate":1.0,"latency_ms":1200}' >/dev/null
	@for i in $$(seq 1 30); do curl -s -o /dev/null http://localhost:8081/ & done; wait; sleep 9
	@echo "\n2) causal RCA:"; curl -s --max-time 120 "$(API)/api/v1/rca?narrate=false&lookback_s=120" | python3 -c "import sys,json;d=json.load(sys.stdin);rc=d.get('root_cause',{});print('   root cause:',rc.get('service'),rc.get('type'),'conf',rc.get('confidence'))"
	@echo "\n3) verifiable remediation (gauntlet -> act):"; curl -s --max-time 120 -X POST "$(API)/api/v1/remediate?lookback_s=120" | python3 -c "import sys,json;d=json.load(sys.stdin);print('   status:',d.get('status'),'| twin passed:',d.get('twin_dry_run',{}).get('passed'),'| id:',d.get('id'))"
	@echo "\n4) autonomous postmortem:"; curl -s --max-time 160 -X POST "$(API)/api/v1/postmortem" | python3 -c "import sys,json;print(json.load(sys.stdin).get('postmortem','(none)'))"
	@curl -s -X DELETE $(API)/api/v1/services/payments/fault >/dev/null
	@echo "\n(demo complete; fault cleared)"

graph: ## Open the live topology viewer in the browser
	@echo "Live topology -> http://localhost:8000/topology"
	@command -v xdg-open >/dev/null && xdg-open http://localhost:8000/topology || true

load: ## Generate traffic (use: make load RPS=10)
	@./scripts/loadgen.sh $(or $(RPS),5) 0

# --- Fault injection ---  e.g. make break S=payments T=latency
break: ## Inject a fault (S=service T=latency|error|crash|leak)
	@curl -s -X POST $(API)/api/v1/services/$(or $(S),payments)/fault \
		-H 'content-type: application/json' \
		-d '{"type":"$(or $(T),latency)","rate":1.0,"latency_ms":1200}' | python3 -m json.tool

heal: ## Clear a fault (S=service)
	@curl -s -X DELETE $(API)/api/v1/services/$(or $(S),payments)/fault | python3 -m json.tool

# --- Data pipeline demo ---
pipeline: ## Run the demo data pipeline (healthy)
	@python3 demo-app/pipeline/pipeline.py

pipeline-bug: ## Run pipeline with a seeded bug (BUG=schema|nulls|volume)
	@python3 demo-app/pipeline/pipeline.py --bug $(or $(BUG),schema) || true
