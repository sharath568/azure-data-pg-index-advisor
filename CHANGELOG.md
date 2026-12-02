# Changelog

## 0.1.0 — 2026-12-01
- Four gates for index proposals: safety (exactly one CREATE INDEX, re-rendered from the parse tree), duplicates,
  hypopg benefit, greedy marginal benefit.
- Proposers: rule-based (`heuristic`), Azure OpenAI / OpenAI-compatible (`llm`), saved answers (`file:`).
- Workload from a SQL file or from `pg_stat_statements` (weighted by calls, `EXPLAIN (GENERIC_PLAN)`).
- `--verify-real`: build in a transaction, time with EXPLAIN ANALYZE, roll back.
- Demo shop (1M orders), hand-written flawed fixture, 19 tests (unit + real PostgreSQL 16 with hypopg).
