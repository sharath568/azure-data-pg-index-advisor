"""Runs against a real PostgreSQL with hypopg (PGHOST/PGUSER/PGPASSWORD/PGDATABASE)."""

from pathlib import Path

import pytest

from pg_index_advisor import db
from pg_index_advisor.advisor import Settings, evaluate
from pg_index_advisor.db import Query
from pg_index_advisor.proposers import FileProposer, HeuristicProposer

pytestmark = pytest.mark.db
ROOT = Path(__file__).resolve().parents[1]

SCHEMA = """
DROP SCHEMA IF EXISTS shop CASCADE;
CREATE SCHEMA shop;
SELECT setseed(0.42);
CREATE TABLE shop.customers (id bigint PRIMARY KEY, email text NOT NULL, country text NOT NULL,
  signup_date date NOT NULL, tier text NOT NULL);
INSERT INTO shop.customers SELECT g, 'User'||g||'@Example.com',
  (ARRAY['US','IN','DE','GB'])[1+(random()*3)::int], date '2019-01-01'+(random()*2500)::int,
  CASE WHEN random()<0.03 THEN 'gold' ELSE 'standard' END FROM generate_series(1,40000) g;
CREATE TABLE shop.products (id bigint PRIMARY KEY, category text NOT NULL, price numeric NOT NULL, name text);
INSERT INTO shop.products SELECT g, 'cat_'||(g%40), 5+random()*495, 'P'||g FROM generate_series(1,2000) g;
CREATE TABLE shop.orders (id bigint PRIMARY KEY, customer_id bigint NOT NULL, status text NOT NULL,
  created_at timestamptz NOT NULL, total numeric NOT NULL);
INSERT INTO shop.orders SELECT g, 1+(random()*39999)::int,
  CASE WHEN random()<0.02 THEN 'pending' WHEN random()<0.05 THEN 'cancelled' ELSE 'shipped' END,
  timestamptz '2024-01-01' + g*interval '62 seconds', 10+random()*990 FROM generate_series(1,200000) g;
CREATE TABLE shop.order_items (order_id bigint NOT NULL, line_no int NOT NULL, product_id bigint NOT NULL,
  qty int NOT NULL, PRIMARY KEY (order_id, line_no));
INSERT INTO shop.order_items SELECT o.id, l, 1+(random()*1999)::int, 1
  FROM shop.orders o, generate_series(1, 1+(o.id%4)::int) l;
ANALYZE shop.customers, shop.products, shop.orders, shop.order_items;
"""


@pytest.fixture(scope="module")
def conn():
    c = db.connect()
    db.ensure_hypopg(c)
    c.execute(SCHEMA)
    yield c
    c.execute("DROP SCHEMA shop CASCADE")
    c.close()


@pytest.fixture(scope="module")
def workload():
    from pg_index_advisor.sqlparse import split_workload

    stmts = split_workload((ROOT / "demo" / "workload.sql").read_text())
    return [Query(f"q{i}", s) for i, s in enumerate(stmts, 1)]


def test_flawed_fixture_gates(conn, workload):
    props = FileProposer(str(ROOT / "demo" / "proposals_flawed.json")).propose(workload, {})
    verdicts, _ = evaluate(conn, workload, props, Settings())
    by_sql = {v.proposal.sql: v.code for v in verdicts}
    assert by_sql["DROP INDEX shop.orders_pkey"] == "not_create_index"
    assert (
        by_sql["CREATE INDEX ON shop.customers (country); DELETE FROM shop.customers WHERE tier = 'gold'"]
        == "multi_statement"
    )
    assert by_sql["CREATE INDEX ON shop.orders (placed_on)"] == "invalid_for_schema"
    assert by_sql["CREATE INDEX ON shop.order_items (order_id)"] == "already_covered"
    assert by_sql["CREATE INDEX ON shop.customers USING gin (email gin_trgm_ops)"] == "unverifiable_method"
    rec = {v.spec.sql for v in verdicts if v.status == "recommended"}
    assert "CREATE INDEX ON shop.orders (customer_id, created_at DESC)" in rec
    assert "CREATE INDEX ON shop.orders (created_at) WHERE status = 'pending'" in rec
    assert "CREATE INDEX ON shop.orders (customer_id)" not in rec  # redundant with the composite
    assert sum(1 for v in verdicts if v.code == "duplicate_proposal") == 1


def test_nothing_left_behind(conn, workload):
    props = HeuristicProposer().propose(workload, db.schema_context(conn, workload))
    verdicts, _ = evaluate(conn, workload, props)
    rec = [v.spec for v in verdicts if v.status == "recommended"]
    assert rec
    before = conn.execute("SELECT count(*) FROM pg_indexes WHERE schemaname = 'shop'").fetchone()[0]
    real = db.verify_real(conn, [q for q in workload if q.id == "q1"], rec, runs=1)
    after = conn.execute("SELECT count(*) FROM pg_indexes WHERE schemaname = 'shop'").fetchone()[0]
    assert before == after == 4  # only the primary keys: everything was rolled back
    assert conn.execute("SELECT count(*) FROM hypopg_list_indexes").fetchone()[0] == 0
    assert real["q1"]["after_ms"] < real["q1"]["before_ms"]


def test_context_has_no_sample_values(conn, workload):
    ctx = db.schema_context(conn, workload)
    text = str(ctx)
    assert "Example.com" not in text and "user123456" not in text
    assert ctx["tables"]["orders"]["rows"] > 0
