PY ?= python

.PHONY: test lint fmt init-db

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check .

fmt:
	$(PY) -m ruff format src tests notebooks

init-db:
	$(PY) -m src.pipeline init-db
