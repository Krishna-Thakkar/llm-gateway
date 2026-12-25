.PHONY: test lint

test: ## Unit and integration tests
	uv run --locked pytest -q

lint: ## Python checks
	uv run --locked ruff check
	uv run --locked ruff format --check
