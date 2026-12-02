# Index advice

Proposer: `file:proposals_flawed.json` · proposals: 13 · recommended: 4 · rejected: 9

Estimated weighted workload cost: **106,806 → 42,801** (**-59.9%**) — planner estimates via hypopg, not timings.

## Recommended

- `CREATE INDEX ON shop.order_items (product_id)`  
  workload cost -28.4% alone, -28.4% on top of earlier picks; est. size 78.4 MB; used by q4
- `CREATE INDEX ON shop.orders (created_at) WHERE status = 'pending'`  
  workload cost -15.0% alone, -15.0% on top of earlier picks; est. size 0.6 MB; used by q3
- `CREATE INDEX ON shop.orders (customer_id, created_at DESC)`  
  workload cost -13.7% alone, -13.7% on top of earlier picks; est. size 52.2 MB; used by q1
- `CREATE INDEX ON shop.customers ((lower(email)))`  
  workload cost -3.0% alone, -3.0% on top of earlier picks; est. size 9.9 MB; used by q2

## Rejected

| Proposal | Gate | Why |
|---|---|---|
| `CREATE INDEX ON shop.customers USING gin (email gin_trgm_ops)` | unverifiable_method | 'gin' indexes cannot be simulated by hypopg, so the benefit cannot be proven here |
| `DROP INDEX shop.orders_pkey` | not_create_index | only CREATE INDEX is allowed, got DropStmt |
| `CREATE INDEX ON shop.customers (country); DELETE FROM shop.customers WHERE tier = 'gold'` | multi_statement | expected 1 statement, got 2 |
| `CREATE INDEX ON shop.order_items (order_id)` | already_covered | existing index order_items_pkey already covers this |
| `CREATE INDEX ON shop.orders (placed_on)` | invalid_for_schema | hypopg: column "placed_on" does not exist |
| `CREATE INDEX ON shop.orders (customer_id, created_at DESC)` | duplicate_proposal | same index proposed twice |
| `CREATE INDEX ON shop.orders (customer_id)` | redundant | -13.7% alone, but only -0.0% once better indexes are in place |
| `CREATE INDEX ON shop.orders (status)` | redundant | -5.8% alone, but only -0.0% once better indexes are in place |
| `CREATE INDEX ON shop.products (category, price)` | small_share | helps q6, but that is only 0.2% of total workload cost (lower --min-marginal to keep it) |

## Per query (planner cost)

| Query | Before | After | Change |
|---|---:|---:|---:|
| q1 | 14,616 | 28 | -99.8% |
| q2 | 4,918 | 1,759 | -64.2% |
| q3 | 15,977 | 4 | -100.0% |
| q4 | 33,262 | 2,977 | -91.0% |
| q5 | 17,122 | 17,122 | +0.0% |
| q6 | 214 | 214 | +0.0% |
| q7 | 5,112 | 5,112 | +0.0% |
| q8 | 15,585 | 15,585 | +0.0% |

## Verified for real (built in a transaction, timed with EXPLAIN ANALYZE, rolled back)

| Query | Before ms | After ms | Speed-up |
|---|---:|---:|---:|
| q1 | 28.01 | 0.02 | 1,217.7× |
| q2 | 23.39 | 0.01 | 1,948.9× |
| q3 | 35.33 | 0.03 | 1,039.0× |
| q4 | 64.32 | 0.79 | 81.9× |
| q5 | 31.33 | 31.23 | plan unchanged (timing noise) |
| q6 | 0.47 | 0.49 | plan unchanged (timing noise) |
| q7 | 7.40 | 7.58 | plan unchanged (timing noise) |
| q8 | 58.69 | 59.58 | plan unchanged (timing noise) |

Build: `CREATE INDEX ON shop.order_items (product_id)` — 661.3 ms

Build: `CREATE INDEX ON shop.orders (created_at) WHERE status = 'pending'` — 55.2 ms

Build: `CREATE INDEX ON shop.orders (customer_id, created_at DESC)` — 399.4 ms

Build: `CREATE INDEX ON shop.customers ((lower(email)))` — 122.2 ms
