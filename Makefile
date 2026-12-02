.PHONY: up down test test-db lint demo

up:
	docker compose up -d --wait

down:
	docker compose down -v

lint:
	ruff check .

test:
	pytest -m "not db" -q

test-db:
	pytest -m db -q

export PGHOST ?= localhost
export PGUSER ?= postgres
export PGPASSWORD ?= postgres

demo:
	psql -d postgres -tc "SELECT 1 FROM pg_database WHERE datname='shop'" | grep -q 1 || psql -d postgres -c "CREATE DATABASE shop"
	PGDATABASE=shop psql -q -f demo/schema.sql
	PGDATABASE=shop pg-index-advisor --workload demo/workload.sql --proposer file:demo/proposals_flawed.json \
		--verify-real --out out/flawed
	PGDATABASE=shop pg-index-advisor --workload demo/workload.sql --proposer heuristic --verify-real --out out/heuristic

demo-llm:
	PGDATABASE=shop pg-index-advisor --workload demo/workload.sql --proposer llm --verify-real --out out/llm
