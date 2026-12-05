PY ?= python

.PHONY: test lint fmt

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check .

fmt:
	$(PY) -m ruff format src tests notebooks
