.PHONY: run lint test

run:
	uv run --locked app.py gui --open-browser

lint:
	uv run --locked ruff check .
	uv run --locked mypy
	uv run --locked lint-imports --no-logo --no-cache linters/importlinter.toml

test:
	uv run --locked pytest
