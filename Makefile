.PHONY: dev stop model test-stores test e2e lint types seed load verify
DEV = POSTGRES_PASSWORD=dev AGENT_API_KEY=tmt_dev MCP_TOKEN=dev ENABLE_TEST_HOOKS=true \
	docker compose -f deploy/compose.yml -f deploy/compose.dev.yml

dev: ## Start everything on http://localhost:8080 with mock providers
	$(DEV) up --build --detach --wait

stop: ## Stop what `make dev` started
	$(DEV) down

model: ## The embedding model of the semantic cache, about 530 MB, once
	uv run --locked python src/tomato/gateway/cache/download.py models/potion-multilingual-128M

test-stores: ## Throwaway Redis and Postgres for the tests
	docker compose -f deploy/compose.test.yml up --detach --wait --quiet-pull

test: model test-stores ## Unit, integration and contract tests
	uv run --locked pytest -q

e2e: ## The admin UI in a real browser and an update under load, after `make dev`
	uv run --locked playwright install chromium
	uv run --locked pytest -q tests/e2e

lint: ## Python and TypeScript checks
	uv run --locked ruff check
	uv run --locked ruff format --check
	cd web && pnpm install --frozen-lockfile --silent && pnpm check

types: ## Generate the types of the web app from the control plane's API
	uv run --locked python -c "import json; from tomato.control.app import app; \
		print(json.dumps(app.openapi()))" > web/openapi.json
	cd web && pnpm dlx openapi-typescript@7.13.0 openapi.json -o src/schema.d.ts
	rm web/openapi.json

seed: ## Create demo teams and send requests as them: make seed URL=http://localhost:8080
	uv run --locked python scripts/seed.py $(URL)

load: ## Measure the gateway on this machine, about 20 minutes: make load MACHINE="MacBook Pro"
	uv run --locked python loadtest/run.py "$(MACHINE)"
	uv run --locked python loadtest/report.py

verify: ## Check a running deployment: make verify URL=https://example.com
	uv run --locked python scripts/verify_live.py $(URL)
