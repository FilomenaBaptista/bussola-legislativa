PY ?= python

.PHONY: test lint fmt

test:
	$(PY) -m pytest -q

lint:
	ruff check .

fmt:
	ruff format .
