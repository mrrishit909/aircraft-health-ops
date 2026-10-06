export DATABASE_URL ?= postgresql://app:app-dev-only@127.0.0.1:55222/app
PY = ./venv/bin/python
BASE = http://127.0.0.1:8222

bootstrap:      ## local virtualenv + database container
	python3 -m venv venv && ./venv/bin/pip install -q -r requirements-dev.txt
	docker compose up -d db
seed:           ## migrate and load the synthetic world (no-op if already seeded)
	$(PY) -m ah.seed --if-empty
dev:            ## API with reload on :8222, jobs run by a local worker
	($(PY) -m core.jobs ah.api &) && $(PY) -m uvicorn ah.api:app --reload --port 8222
test:
	$(PY) -m pytest --cov=ah --cov=core --cov-report=term-missing
demo:           ## the full stack in Docker, then the demo scenario against it
	docker compose up --build -d --wait && $(PY) -m core.scenario $(BASE)
load-test:      ## run `make demo` first
	$(PY) -m core.loadtest $(BASE) air-maintenance_manager-demo 32 10 "GET /v1/aircraft/fecd430c-8be0-5366-a9bc-083eb2b54af2/health" "GET /v1/components/29e6762e-c030-5ba9-ae17-1097ab43b66e/rul" "GET /v1/reliability/ata/72"
reset:          ## drop all data (volume included)
	docker compose down -v
.PHONY: bootstrap seed dev test demo load-test reset
