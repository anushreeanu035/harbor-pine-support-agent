PY ?= python3
PORT ?= 8111

.PHONY: help seed api chat web eval test clean

help:
	@echo "make seed   - build data/store.db"
	@echo "make api    - run the mock order service on :$(PORT)"
	@echo "make chat   - interactive CLI against a running order service"
	@echo "make web    - web app on :8080 (needs the API running)"
	@echo "make eval   - run the bundled evaluation set"
	@echo "make test   - run the grounding-check tests for the optional LLM layer"

seed:
	$(PY) data/seed_db.py

api:
	$(PY) mock_service/server.py --port $(PORT)

chat:
	$(PY) -m app.cli --base-url http://127.0.0.1:$(PORT)

web:
	$(PY) web/server.py --port 8080 --base-url http://127.0.0.1:$(PORT)

eval:
	$(PY) evals/run_eval.py

test:
	$(PY) tests/test_grounding.py

clean:
	rm -f data/store.db evals/report.json evals/report.md
	rm -rf traces/*.json
