PY ?= python3
BIN := .venv/bin

.PHONY: install test run-once digest lint

install:
	$(PY) -m venv .venv
	$(BIN)/pip install -q -e ".[dev,anthropic]"
	@test -f .env || (cp .env.example .env && chmod 600 .env && echo "Created .env, fill in your secrets")

test:
	$(BIN)/pytest -q

run-once:
	$(BIN)/jobradar run-once

digest:
	$(BIN)/jobradar digest

lint:
	$(BIN)/ruff check src tests
