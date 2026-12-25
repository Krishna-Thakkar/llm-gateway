.PHONY: dev stop test-stores test lint verify
DEV = POSTGRES_PASSWORD=dev ENABLE_TEST_HOOKS=true \
	docker compose -f deploy/compose.yml -f deploy/compose.dev.yml

dev: ## Start everything on http://localhost:8080 with mock providers
	$(DEV) up --build --detach --wait

stop: ## Stop what `make dev` started
	$(DEV) down

test-stores: ## Throwaway Redis and Postgres for the tests
	docker compose -f deploy/compose.test.yml up --detach --wait --quiet-pull

test: test-stores ## Unit, integration and contract tests
	uv run --locked pytest -q

lint: ## Python checks
	uv run --locked ruff check
	uv run --locked ruff format --check

verify: ## Check a running deployment: make verify URL=https://example.com
	uv run --locked python scripts/verify_live.py $(URL)
