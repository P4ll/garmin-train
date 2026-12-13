.PHONY: run lint test

run:
	uv run --locked app.py gui --open-browser

lint:
	uv run --locked ruff check .

test:
	uv run --locked pytest
