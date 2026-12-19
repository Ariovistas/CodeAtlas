.PHONY: install ui lint test demo serve eval docker clean

install:            ## editable install with dev tools
	pip install -e '.[dev]'

ui:                 ## build the React web app into src/codeatlas/api/static
	cd frontend && npm ci && npm run build

lint:
	ruff check src tests scripts

test:
	pytest -q

demo:               ## sample repos, imports, search, graph, ask, compare, webhook sync, eval
	python scripts/demo.py

serve:
	CODEATLAS_HOME=.codeatlas-demo codeatlas serve

eval:               ## refresh docs/eval from the demo workspace
	python scripts/demo.py --write-docs

docker:
	docker compose up --build

clean:
	rm -rf .codeatlas-demo demo-data .pytest_cache .ruff_cache eval-out
