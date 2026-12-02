"""Everything that talks to PostgreSQL. Read-only except for hypopg (session-local, never on disk)
and the optional transactional verification, which always rolls back."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

import psycopg

from .sqlparse import IndexSpec, redact, tables_in


@dataclass
class Query:
    id: str
    sql: str
    weight: float = 1.0  # e.g. calls from pg_stat_statements
    generic: bool = False  # has $n parameters -> EXPLAIN (GENERIC_PLAN)


def connect(dsn: str | None = None) -> psycopg.Connection:
    # ClientCursor sends plain text: pg_stat_statements queries contain $1, $2 ... which must reach
    # EXPLAIN (GENERIC_PLAN) untouched instead of being treated as bind parameters.
    conn = psycopg.connect(dsn or "", autocommit=True, cursor_factory=psycopg.ClientCursor)
    conn.execute("SET statement_timeout = '60s'")
    return conn


def server_version(conn) -> int:
    return conn.info.server_version


def ensure_hypopg(conn) -> None:
    row = conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'hypopg'").fetchone()
    if not row:
        try:
            conn.execute("CREATE EXTENSION IF NOT EXISTS hypopg")
        except psycopg.Error as e:
            raise SystemExit(
                "hypopg is not installed. On Azure Database for PostgreSQL Flexible Server add HYPOPG to the "
                "azure.extensions server parameter, then run: CREATE EXTENSION hypopg;\n" + str(e)
            ) from None


def workload_from_pg_stat_statements(conn, top: int = 20, min_calls: int = 5) -> list[Query]:
    rows = conn.execute(
        """
        SELECT queryid::text, query, calls, total_exec_time
        FROM pg_stat_statements
        WHERE calls >= %s AND query ~* '^\\s*(select|with)' AND query !~* 'pg_catalog|pg_stat|hypopg'
        ORDER BY total_exec_time DESC
        LIMIT %s
        """,
        (min_calls, top),
    ).fetchall()
    return [Query(id=f"pss_{qid}", sql=q, weight=float(calls), generic="$1" in q) for qid, q, calls, _ in rows]


def explain(conn, q: Query) -> dict:
    opts = "FORMAT JSON, GENERIC_PLAN" if q.generic else "FORMAT JSON"
    plan = conn.execute(f"EXPLAIN ({opts}) {q.sql}").fetchone()[0]
    if isinstance(plan, str):
        plan = json.loads(plan)
    return plan[0]["Plan"]


def plan_indexes(plan: dict) -> set[str]:
    found = set()
    stack = [plan]
    while stack:
        n = stack.pop()
        if "Index Name" in n:
            found.add(n["Index Name"])
        stack.extend(n.get("Plans", []))
    return found


@dataclass
class Cost:
    total: float
    indexes: set[str]


def workload_costs(conn, queries: list[Query]) -> dict[str, Cost]:
    out = {}
    for q in queries:
        p = explain(conn, q)
        out[q.id] = Cost(total=float(p["Total Cost"]), indexes=plan_indexes(p))
    return out


def hypo_create(conn, spec: IndexSpec) -> tuple[int, str]:
    oid, name = conn.execute("SELECT indexrelid, indexname FROM hypopg_create_index(%s)", (spec.sql,)).fetchone()
    return int(oid), name


def hypo_drop(conn, oid: int) -> None:
    conn.execute("SELECT hypopg_drop_index(%s)", (oid,))


def hypo_reset(conn) -> None:
    conn.execute("SELECT hypopg_reset()")


def hypo_size_bytes(conn, oid: int) -> int:
    return int(conn.execute("SELECT hypopg_relation_size(%s)", (oid,)).fetchone()[0])


def existing_indexes(conn, tables: set[str]) -> list[dict]:
    rows = conn.execute(
        """
        SELECT n.nspname, t.relname, i.relname, pg_get_indexdef(ix.indexrelid), ix.indisunique,
               pg_relation_size(ix.indexrelid)
        FROM pg_index ix
        JOIN pg_class i ON i.oid = ix.indexrelid
        JOIN pg_class t ON t.oid = ix.indrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        WHERE t.relname = ANY(%s) AND n.nspname NOT IN ('pg_catalog', 'information_schema')
        ORDER BY 2, 3
        """,
        (list(tables),),
    ).fetchall()
    return [
        {"schema": s, "table": t, "name": i, "definition": d, "unique": u, "bytes": b}
        for s, t, i, d, u, b in rows
    ]


def schema_context(conn, queries: list[Query]) -> dict:
    """What the model is allowed to see: column names/types, row counts, selectivity stats, existing
    indexes, write activity, and the workload with literals redacted. No sample rows, no most-common
    values (they can contain personal data)."""
    tables: set[str] = set()
    for q in queries:
        tables |= tables_in(q.sql)
    tabs = {}
    for (schema, rel, reltuples, n_ins, n_upd, n_del, seq, idx) in conn.execute(
        """
        SELECT n.nspname, c.relname, c.reltuples::bigint,
               coalesce(s.n_tup_ins,0), coalesce(s.n_tup_upd,0), coalesce(s.n_tup_del,0),
               coalesce(s.seq_scan,0), coalesce(s.idx_scan,0)
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
        WHERE c.relkind IN ('r','p') AND c.relname = ANY(%s)
          AND n.nspname NOT IN ('pg_catalog','information_schema')
        """,
        (list(tables),),
    ).fetchall():
        tabs[rel] = {
            "schema": schema,
            "rows": int(reltuples),
            "writes": {"inserts": n_ins, "updates": n_upd, "deletes": n_del},
            "scans": {"seq": seq, "index": idx},
            "columns": [],
        }
    for rel, col, typ, n_distinct, null_frac, corr in conn.execute(
        """
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod),
               s.n_distinct, s.null_frac, s.correlation
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_stats s ON s.schemaname = n.nspname AND s.tablename = c.relname AND s.attname = a.attname
        WHERE c.relname = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped
          AND n.nspname NOT IN ('pg_catalog','information_schema')
        ORDER BY c.relname, a.attnum
        """,
        (list(tables),),
    ).fetchall():
        if rel in tabs:
            tabs[rel]["columns"].append(
                {
                    "name": col,
                    "type": typ,
                    "n_distinct": None if n_distinct is None else float(n_distinct),
                    "null_frac": None if null_frac is None else round(float(null_frac), 4),
                    "correlation": None if corr is None else round(float(corr), 3),
                }
            )
    return {
        "server_version": server_version(conn),
        "tables": tabs,
        "existing_indexes": [
            {k: v for k, v in ix.items() if k in ("table", "name", "definition")}
            for ix in existing_indexes(conn, tables)
        ],
        "workload": [{"id": q.id, "weight": q.weight, "sql": redact(q.sql)} for q in queries],
    }


def verify_real(conn, queries: list[Query], specs: list[IndexSpec], runs: int = 3) -> dict[str, dict]:
    """Build the chosen indexes for real inside ONE transaction, time each query with EXPLAIN ANALYZE
    before and after, then ROLL BACK. Nothing persists. CREATE INDEX takes a SHARE lock (blocks writes)
    for the duration, so only run this against a dev/test copy."""

    def timed(q: Query) -> float:
        best = None
        for _ in range(runs):
            t0 = time.perf_counter()
            plan = conn.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {q.sql}").fetchone()[0]
            _ = time.perf_counter() - t0
            if isinstance(plan, str):
                plan = json.loads(plan)
            ms = float(plan[0]["Execution Time"])
            best = ms if best is None else min(best, ms)
        return best

    real_q = [q for q in queries if not q.generic]
    result: dict[str, dict] = {}
    with conn.transaction(force_rollback=True):
        conn.execute("SET LOCAL lock_timeout = '5s'")
        hypo_reset(conn)
        for q in real_q:
            result[q.id] = {"before_ms": timed(q), "indexes_before": sorted(plan_indexes(explain(conn, q)))}
        build = []
        for s in specs:
            t0 = time.perf_counter()
            conn.execute(s.sql)
            build.append({"sql": s.sql, "build_ms": round((time.perf_counter() - t0) * 1000, 1)})
        conn.execute("ANALYZE " + ", ".join(sorted({s.qualified_table for s in specs})) if specs else "SELECT 1")
        for q in real_q:
            result[q.id]["after_ms"] = timed(q)
            result[q.id]["indexes_used"] = sorted(plan_indexes(explain(conn, q)))
    result["_build"] = build  # type: ignore[assignment]
    return result
