.PHONY: test-stores test lint

test-stores: ## Throwaway Redis and Postgres for the tests
	docker compose -f deploy/compose.test.yml up -d --wait --quiet-pull

test: test-stores ## Unit and integration tests
	uv run --locked pytest -q

lint: ## Python checks
	uv run --locked ruff check
	uv run --locked ruff format --check
