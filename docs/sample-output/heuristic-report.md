# Index advice

Proposer: `heuristic` · proposals: 10 · recommended: 5 · rejected: 5

Estimated weighted workload cost: **106,806 → 22,086** (**-79.3%**) — planner estimates via hypopg, not timings.

## Recommended

- `CREATE INDEX ON shop.orders (created_at)`  
  workload cost -29.6% alone, -29.6% on top of earlier picks; est. size 31.4 MB; used by q3, q5
- `CREATE INDEX ON shop.order_items (product_id)`  
  workload cost -28.4% alone, -28.4% on top of earlier picks; est. size 78.4 MB; used by q4
- `CREATE INDEX ON shop.orders (customer_id, created_at DESC)`  
  workload cost -13.7% alone, -13.7% on top of earlier picks; est. size 52.2 MB; used by q1
- `CREATE INDEX ON shop.customers (country, tier, signup_date)`  
  workload cost -4.8% alone, -4.8% on top of earlier picks; est. size 14.4 MB; used by q7
- `CREATE INDEX ON shop.customers ((lower(email)))`  
  workload cost -3.0% alone, -3.0% on top of earlier picks; est. size 9.9 MB; used by q2

## Rejected

| Proposal | Gate | Why |
|---|---|---|
| `CREATE INDEX ON shop.order_items (order_id)` | already_covered | existing index order_items_pkey already covers this |
| `CREATE INDEX ON shop.orders (id)` | already_covered | existing index orders_pkey already covers this |
| `CREATE INDEX ON shop.orders (status, created_at)` | redundant | -14.9% alone, but only -0.1% once better indexes are in place |
| `CREATE INDEX ON shop.orders (status)` | redundant | -5.8% alone, but only -0.0% once better indexes are in place |
| `CREATE INDEX ON shop.products (category, price)` | small_share | helps q6, but that is only 0.2% of total workload cost (lower --min-marginal to keep it) |

## Per query (planner cost)

| Query | Before | After | Change |
|---|---:|---:|---:|
| q1 | 14,616 | 28 | -99.8% |
| q2 | 4,918 | 1,759 | -64.2% |
| q3 | 15,977 | 220 | -98.6% |
| q4 | 33,262 | 2,977 | -91.0% |
| q5 | 17,122 | 1,297 | -92.4% |
| q6 | 214 | 214 | +0.0% |
| q7 | 5,112 | 5 | -99.9% |
| q8 | 15,585 | 15,585 | +0.0% |

## Verified for real (built in a transaction, timed with EXPLAIN ANALYZE, rolled back)

| Query | Before ms | After ms | Speed-up |
|---|---:|---:|---:|
| q1 | 25.68 | 0.03 | 951.1× |
| q2 | 26.65 | 0.01 | 3,807.0× |
| q3 | 39.30 | 0.36 | 108.3× |
| q4 | 63.67 | 0.77 | 83.2× |
| q5 | 30.95 | 4.05 | 7.6× |
| q6 | 0.51 | 0.45 | plan unchanged (timing noise) |
| q7 | 7.50 | 0.02 | 468.9× |
| q8 | 65.49 | 59.85 | plan unchanged (timing noise) |

Build: `CREATE INDEX ON shop.orders (created_at)` — 210.8 ms

Build: `CREATE INDEX ON shop.order_items (product_id)` — 648.1 ms

Build: `CREATE INDEX ON shop.orders (customer_id, created_at DESC)` — 384.0 ms

Build: `CREATE INDEX ON shop.customers (country, tier, signup_date)` — 172.8 ms

Build: `CREATE INDEX ON shop.customers ((lower(email)))` — 140.5 ms
