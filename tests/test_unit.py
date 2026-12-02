import json
from types import SimpleNamespace

import pytest

from pg_index_advisor.db import Query
from pg_index_advisor.proposers import HeuristicProposer, LLMProposer, parse_model_json
from pg_index_advisor.sqlparse import ProposalRejected, parse_index_proposal, query_shape, redact


@pytest.mark.parametrize(
    "sql,code",
    [
        ("", "empty"),
        ("DROP TABLE orders", "not_create_index"),
        ("CREATE INDEX ON a (b); DELETE FROM a", "multi_statement"),
        ("CREATE INDEX ON a USING gin (doc)", "unverifiable_method"),
        ("CREATE INDEX ON a USING gist (geom)", "unverifiable_method"),
        ("CREATE INDEX ON a (b) TABLESPACE fast", "tablespace"),
        ("CREATE INDX ON a (b)", "parse_error"),
        ("SELECT pg_sleep(100)", "not_create_index"),
    ],
)
def test_safety_gate_rejects(sql, code):
    with pytest.raises(ProposalRejected) as e:
        parse_index_proposal(sql)
    assert e.value.code == code


def test_canonical_form_drops_name_and_concurrently():
    s = parse_index_proposal(
        "create index concurrently if not exists my_ix on shop.orders (customer_id, created_at desc) "
        "include (total) where status = 'pending'"
    )
    assert s.sql == (
        "CREATE INDEX ON shop.orders (customer_id, created_at DESC) INCLUDE (total) WHERE status = 'pending'"
    )
    assert s.plain_key_columns() == ("customer_id", "created_at")
    assert s.concurrently_sql("ix_a").startswith("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_a ON shop.orders")


def test_brin_keeps_method():
    assert "USING brin" in parse_index_proposal("create index on t using brin (ts)").sql


def test_expression_index():
    s = parse_index_proposal("CREATE INDEX ON customers ((lower(email)))")
    assert s.keys == ("lower(email)",)


def test_redact_hides_literals():
    r = redact("select * from customers where email = 'alice@example.com' and id = 42")
    assert "alice" not in r and "42" not in r and "$1" in r


def test_query_shape():
    s = query_shape(
        "select * from orders o join customers c on c.id = o.customer_id "
        "where lower(c.email) = 'x' and o.status = 'a' and o.created_at > now() order by o.created_at desc"
    )
    assert s.eq["orders"] == ["status"]
    assert s.rng["orders"] == ["created_at"]
    assert s.expr_eq["customers"] == ["lower(email)"]
    assert s.order["orders"] == [("created_at", True)]
    assert "customer_id" in s.join["orders"]


def test_heuristic_qualifies_schema():
    ctx = {"tables": {"orders": {"schema": "shop"}}}
    q = [Query("q1", "select * from shop.orders where customer_id = 1 order by created_at desc")]
    got = [p.sql for p in HeuristicProposer().propose(q, ctx)]
    assert got == ["CREATE INDEX ON shop.orders (customer_id, created_at DESC)"]


def test_parse_model_json_tolerates_prose():
    text = 'Sure! {"indexes": [{"sql": "CREATE INDEX ON t (a)", "why": "q1"}]} hope this helps'
    ps = parse_model_json(text, "llm:x")
    assert [p.sql for p in ps] == ["CREATE INDEX ON t (a)"]


def test_llm_proposer_sends_redacted_context_only():
    sent = {}

    class FakeCompletions:
        def create(self, **kw):
            sent.update(kw)
            content = json.dumps({"indexes": [{"sql": "CREATE INDEX ON t (a)", "why": "q1"}]})
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    ctx = {"tables": {}, "workload": [{"id": "q1", "sql": redact("select * from t where a = 'secret'")}]}
    out = LLMProposer(model="m", client=client).propose([], ctx)
    assert out[0].sql == "CREATE INDEX ON t (a)"
    user_msg = sent["messages"][1]["content"]
    assert "secret" not in user_msg
    assert sent["response_format"] == {"type": "json_object"}
