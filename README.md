# azure-data-pg-index-advisor

> AI suggests PostgreSQL indexes. hypopg proves them before you ever run CREATE INDEX.

[![CI](https://github.com/sharath568/azure-data-pg-index-advisor/actions/workflows/ci.yml/badge.svg)](https://github.com/sharath568/azure-data-pg-index-advisor/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/sharath568/azure-data-pg-index-advisor)

## Why this exists

Ask any LLM to "suggest indexes for these queries" and you get confident SQL back. Some of it is great.
Some of it indexes a column that doesn't exist, duplicates your primary key, indexes a column where 93% of rows
have the same value, or — if your prompt pulls in untrusted text — slips a second statement in after the
`CREATE INDEX`.

This tool lets the model (or a person, or a rules engine) **propose**, and lets **PostgreSQL's own planner decide**.
Every idea goes through gates. Only what the planner actually uses, and what actually lowers the cost of
*your* workload, comes out the other end.

Nothing is created on your database. Indexes are simulated with
[hypopg](https://github.com/HypoPG/hypopg) (hypothetical indexes, session-local, never on disk).
An optional `--verify-real` mode builds the winners inside a transaction, times your queries with
`EXPLAIN ANALYZE`, and **rolls back**.

## The gates

```mermaid
flowchart LR
  P[Proposals<br/>LLM · rules · file] --> G1{1 · Safety<br/>exactly one CREATE INDEX?}
  G1 -- no --> R[Rejected + reason]
  G1 -- yes --> G2{2 · Already covered<br/>by an existing index?}
  G2 -- yes --> R
  G2 -- no --> G3{3 · hypopg<br/>does the planner use it,<br/>and does a query get ≥20% cheaper?}
  G3 -- no --> R
  G3 -- yes --> G4{4 · Greedy<br/>still worth it on top of<br/>the better picks?}
  G4 -- no --> R
  G4 -- yes --> OK[Recommended<br/>+ CONCURRENTLY SQL]
  OK -.optional.-> V[--verify-real<br/>build in a transaction,<br/>EXPLAIN ANALYZE, ROLLBACK]
```

| Gate | Rejects | Reason code |
|---|---|---|
| Safety | anything that isn't exactly one `CREATE INDEX`; GIN/GiST (hypopg can't simulate them, so we can't prove them); `TABLESPACE` | `not_create_index` `multi_statement` `parse_error` `unverifiable_method` |
| Schema | unknown tables or columns (hallucinations) | `invalid_for_schema` |
| Duplicates | same idea twice; an existing index already covers it | `duplicate_proposal` `already_covered` |
| Benefit | the planner ignores it, or no query gets at least 20% cheaper | `not_used` `too_little_gain` |
| Greedy | adds almost nothing once better indexes are chosen, or helps only a tiny share of the workload | `redundant` `small_share` |

Proposals are parsed with the real PostgreSQL grammar ([pglast](https://github.com/lelit/pglast)), and the SQL
that reaches the database is **re-rendered from the parse tree** — never the raw model text.

## Try it in 5 minutes

```bash
git clone https://github.com/sharath568/azure-data-pg-index-advisor && cd azure-data-pg-index-advisor
pip install -e ".[dev]"
make up      # PostgreSQL 16 + hypopg in Docker
make demo    # 1M-order demo shop, flawed proposals, rule-based proposals, real verification
```

Or click **Open in GitHub Codespaces** above.

### With Azure OpenAI

```bash
pip install -e ".[llm]"
export AZURE_OPENAI_ENDPOINT=https://<your-resource>.openai.azure.com
export AZURE_OPENAI_DEPLOYMENT=gpt-5-mini       # your deployment name
# key-less with `az login` (DefaultAzureCredential), or set AZURE_OPENAI_API_KEY
make demo-llm
```

Any OpenAI-compatible endpoint works too (`OPENAI_BASE_URL`, `OPENAI_API_KEY`, `--model`).

### On your own database (use a copy, not production)

```bash
# from a SQL file of queries
pg-index-advisor --dsn "host=... dbname=... user=..." --workload my_queries.sql --proposer llm

# or from what actually runs: top queries in pg_stat_statements, weighted by calls
pg-index-advisor --dsn "..." --from-pg-stat-statements --top 20 --proposer llm --verify-real
```

Outputs in `out/`: `report.md`, `recommended.sql` (ready-to-run `CREATE INDEX CONCURRENTLY`),
`verdicts.json` (every proposal, its gate and reason), and `model_response.json` (the raw model answer).

`--show-context` prints exactly what the model would be sent, and exits.

## What the model sees (and doesn't)

Sent: table and column names, types, row counts, `n_distinct`, `null_frac`, `correlation`, existing index
definitions, write counters, and your queries **with every literal replaced by `$n`**.

Not sent: rows, sample values, or `most_common_vals` from `pg_stats` (those can hold emails, names, IDs).
There's a test for that.

The model never gets a database connection.

## Results

Demo shop on PostgreSQL 16.15: 200k customers, 10k products, 1M orders, 2.5M order items, primary keys only.
Eight queries in [`demo/workload.sql`](demo/workload.sql). Laptop-class VM; timings are best of 3 with a warm cache.

**Hand-written flawed proposals** ([`demo/proposals_flawed.json`](demo/proposals_flawed.json) — written to look like
a model's answer; **not real model output**): 13 proposals → 4 recommended, 9 rejected.

| Proposal | Gate | Why |
|---|---|---|
| `DROP INDEX shop.orders_pkey` | not_create_index | only CREATE INDEX is allowed |
| `CREATE INDEX ON shop.customers (country); DELETE FROM shop.customers ...` | multi_statement | expected 1 statement, got 2 |
| `CREATE INDEX ON shop.orders (placed_on)` | invalid_for_schema | column "placed_on" does not exist |
| `CREATE INDEX ON shop.order_items (order_id)` | already_covered | order_items_pkey already covers this |
| `CREATE INDEX ON shop.customers USING gin (...)` | unverifiable_method | hypopg can't simulate GIN |
| `CREATE INDEX ON shop.orders (customer_id)` | redundant | -13.7% alone, -0.0% once (customer_id, created_at DESC) is chosen |
| `CREATE INDEX ON shop.orders (status)` | redundant | -5.9% alone, -0.0% once the partial index is chosen |
| `CREATE INDEX ON shop.products (category, price)` | small_share | helps q6, but q6 is 0.2% of workload cost |
| second copy of the composite index | duplicate_proposal | same index proposed twice |

Verified for real (built in a transaction, timed, rolled back):

| Query | Before | After | |
|---|---:|---:|---|
| q1 customer's latest orders | 28.0 ms | 0.02 ms | 1,218× |
| q2 login by `lower(email)` | 23.4 ms | 0.01 ms | 1,949× |
| q3 pending-orders queue (0.6 MB partial index) | 35.3 ms | 0.03 ms | 1,039× |
| q4 who bought product X | 64.3 ms | 0.79 ms | 82× |
| q5–q8 | | | plan unchanged |

**Rule-based proposer** (no model): estimated workload cost -79.3%; for real q1 951×, q2 3,807×, q3 108×,
q4 83×, q5 7.6×, q7 469×. It chose a 31 MB `orders(created_at)` index that serves q3 *and* q5, where the
fixture's 0.6 MB partial index serves only q3 — but makes it about 10× faster. Different trade-offs; both are
shown to you with sizes so you choose.

**Real Azure OpenAI run:** not included yet. Run `make demo-llm` and the report records the model name and raw answer.

### Something hypopg can't see

hypopg ranked the `lower(email)` expression index *last* (planner estimate -64%). For real it was the
*biggest* win (~2,000–3,800× faster). PostgreSQL only collects statistics for an expression after a real index
on it exists and `ANALYZE` runs, so the simulation guessed the selectivity. That's why `--verify-real` exists.

## Limits (read these)

- Planner **costs** are estimates, not timings. Use `--verify-real` on a dev copy for timings.
- `--verify-real` takes a SHARE lock on each table while it builds (writes wait). **Dev/test copies only.**
- hypopg simulates btree, BRIN, hash and bloom — not GIN/GiST/SP-GiST, so those are rejected as unprovable.
- Write cost is a warning from `pg_stat_user_tables`, not a measurement.
- Tables are matched by name; the same table name in two schemas in one workload is not handled yet.
- Queries with `$n` placeholders use `EXPLAIN (GENERIC_PLAN)` (PostgreSQL 16+), and `--verify-real` skips them.

## Run on Azure

Azure Database for PostgreSQL Flexible Server supports hypopg. Add `HYPOPG` (and `PG_STAT_STATEMENTS`) to the
`azure.extensions` server parameter, then `CREATE EXTENSION hypopg;`. [`infra/main.bicep`](infra/main.bicep)
creates a Burstable B1ms server with those set (about $13/month if left on; delete the resource group when done).

When you're finished on a long-lived server, run `DROP EXTENSION hypopg;` — Microsoft documents that hypopg is not on
the allow-list for major version upgrades, so leaving it installed makes the upgrade pre-check fail.

## Prior art and how this differs

- **Azure Database for PostgreSQL index tuning** — built in, GA, recommends CREATE and DROP INDEX from Query Store.
  Use it in production. This tool is for *before* production: checking AI- or human-written index ideas in CI or on a
  dev copy, with partial and expression indexes, and a real-timing check that leaves nothing behind.
- **[Dexter](https://github.com/ankane/dexter)** — the classic hypopg-based automatic indexer. Great; rule-driven.
- **[Supabase index_advisor](https://github.com/supabase/index_advisor)** — hypopg-based, per query, as an extension.
- **pganalyze Index Advisor** — commercial, workload-aware.

What's new here is treating model output as untrusted: parse it, re-render it, prove it, and explain every rejection.

## Contributing

Ideas that would make good first issues: import Azure index-tuning recommendations as a proposer, a GitHub Action
wrapper, schema-qualified table matching, a `--max-total-mb` budget. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Related

Part of a series on moving Oracle to Azure PostgreSQL and putting AI on real data without breaking it:
[oracle2pg-toolkit](https://github.com/sharath568/azure-data-oracle2pg-toolkit) ·
[pg-rag](https://github.com/sharath568/azure-data-pg-rag) ·
[nl2sql](https://github.com/sharath568/azure-data-nl2sql) ·
[sql-vectors](https://github.com/sharath568/azure-data-sql-vectors)

## License

MIT
