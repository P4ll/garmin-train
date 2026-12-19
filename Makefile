.PHONY: run lint test

run:
	uv run --locked app.py gui --open-browser

lint:
	uv run --locked ruff check .
	uv run --locked mypy
	uv run --locked python check_layers.py

test:
	uv run --locked pytest
