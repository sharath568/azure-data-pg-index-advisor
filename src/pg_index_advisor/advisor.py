"""The gates. A proposal only becomes a recommendation if PostgreSQL's own planner agrees it helps."""

from __future__ import annotations

from dataclasses import dataclass, field

import psycopg

from . import db
from .db import Cost, Query
from .sqlparse import IndexSpec, ProposalRejected, parse_index_proposal


@dataclass
class Proposal:
    sql: str
    why: str = ""
    source: str = ""


@dataclass
class Verdict:
    proposal: Proposal
    status: str  # recommended | rejected
    code: str  # stable reason code
    detail: str
    spec: IndexSpec | None = None
    size_bytes: int | None = None
    used_by: list[str] = field(default_factory=list)
    per_query: dict[str, tuple[float, float]] = field(default_factory=dict)  # id -> (before, after)
    gain_pct: float = 0.0  # weighted workload cost reduction, alone
    marginal_pct: float = 0.0  # reduction on top of already-chosen indexes
    write_heavy: bool = False


@dataclass
class Settings:
    min_query_gain_pct: float = 20.0  # at least one query must get this much cheaper
    min_marginal_pct: float = 1.0  # and the whole workload must still improve this much given earlier picks
    max_index_mb: float | None = None
    write_heavy_ratio: float = 0.1  # index-touching writes per row read above which we warn


def _weighted(costs: dict[str, Cost], queries: list[Query]) -> float:
    return sum(costs[q.id].total * q.weight for q in queries)


def _same_index(spec: IndexSpec, existing_def: str) -> bool:
    """True if an existing index already serves this one: same table/method, same predicate,
    and the proposal's key list is a leading prefix of the existing index's keys."""
    try:
        ex = parse_index_proposal(existing_def)
    except ProposalRejected:
        return False
    if ex.table != spec.table or ex.method != spec.method or (ex.where or None) != (spec.where or None):
        return False
    a, b = spec.plain_key_columns(), ex.plain_key_columns()
    if spec.method != "btree":
        return a == b
    return b[: len(a)] == a and set(spec.include) <= set(ex.include) | set(b)


def evaluate(
    conn: psycopg.Connection,
    queries: list[Query],
    proposals: list[Proposal],
    settings: Settings | None = None,
) -> tuple[list[Verdict], dict[str, Cost]]:
    settings = settings or Settings()
    db.hypo_reset(conn)
    baseline = db.workload_costs(conn, queries)
    base_total = _weighted(baseline, queries)

    tables = set()
    verdicts: list[Verdict] = []
    staged: list[Verdict] = []

    # Gate 1: safety (parse) and Gate 2: duplicates, Gate 3: simulate alone.
    parsed: list[Verdict] = []
    for p in proposals:
        try:
            spec = parse_index_proposal(p.sql)
        except ProposalRejected as e:
            verdicts.append(Verdict(p, "rejected", e.code, e.message))
            continue
        tables.add(spec.table)
        parsed.append(Verdict(p, "pending", "", "", spec=spec))

    existing = db.existing_indexes(conn, tables) if tables else []
    stats = {}
    if tables:
        for rel, upd, dele, hot, seq, idx in conn.execute(
            """SELECT relname, n_tup_upd, n_tup_del, n_tup_hot_upd, seq_tup_read, coalesce(idx_tup_fetch,0)
               FROM pg_stat_user_tables WHERE relname = ANY(%s)""",
            (list(tables),),
        ).fetchall():
            # Updates and deletes vs rows read. Inserts are left out so a freshly loaded table
            # does not look write-heavy; HOT updates do not touch indexes.
            stats[rel] = (upd - hot + dele, seq + idx)

    seen_sql: dict[str, Verdict] = {}
    for v in parsed:
        spec = v.spec
        assert spec is not None
        if spec.sql in seen_sql:
            _reject(verdicts, v, "duplicate_proposal", "same index proposed twice")
            continue
        dup = next((e for e in existing if e["table"] == spec.table and _same_index(spec, e["definition"])), None)
        if dup:
            _reject(verdicts, v, "already_covered", f"existing index {dup['name']} already covers this")
            continue
        try:
            oid, name = db.hypo_create(conn, spec)
        except psycopg.Error as e:
            msg = (e.diag.message_primary or str(e)).strip()
            _reject(verdicts, v, "invalid_for_schema", msg)
            continue
        try:
            v.size_bytes = db.hypo_size_bytes(conn, oid)
            after = db.workload_costs(conn, queries)
        finally:
            db.hypo_drop(conn, oid)
        v.used_by = [q.id for q in queries if name in after[q.id].indexes]
        v.per_query = {qid: (baseline[qid].total, after[qid].total) for qid in v.used_by}
        new_total = _weighted(after, queries)
        v.gain_pct = 100.0 * (base_total - new_total) / base_total if base_total else 0.0
        best_q = max(
            (100.0 * (b - a) / b for b, a in v.per_query.values() if b > 0),
            default=0.0,
        )
        w, r = stats.get(spec.table, (0, 0))
        v.write_heavy = w > 10_000 and w / max(r, 1) > settings.write_heavy_ratio
        seen_sql[spec.sql] = v
        if not v.used_by:
            _reject(verdicts, v, "not_used", "the planner does not use this index for any workload query")
        elif best_q < settings.min_query_gain_pct:
            _reject(
                verdicts, v, "too_little_gain",
                f"best query improves only {best_q:.1f}% (needs {settings.min_query_gain_pct:.0f}%)",
            )
        elif settings.max_index_mb and v.size_bytes and v.size_bytes / 1e6 > settings.max_index_mb:
            _reject(verdicts, v, "too_big", f"estimated {v.size_bytes/1e6:.0f} MB > {settings.max_index_mb} MB")
        else:
            staged.append(v)

    # Gate 4: greedy, marginal benefit given what is already chosen (removes redundant picks).
    staged.sort(key=lambda v: v.gain_pct, reverse=True)
    chosen_oids: list[int] = []
    current_total = base_total
    try:
        for v in staged:
            assert v.spec is not None
            oid, _ = db.hypo_create(conn, v.spec)
            costs = db.workload_costs(conn, queries)
            new_total = _weighted(costs, queries)
            v.marginal_pct = 100.0 * (current_total - new_total) / base_total if base_total else 0.0
            if v.marginal_pct < settings.min_marginal_pct:
                db.hypo_drop(conn, oid)
                if v.gain_pct >= settings.min_marginal_pct:
                    _reject(
                        verdicts, v, "redundant",
                        f"-{v.gain_pct:.1f}% alone, but only -{v.marginal_pct:.1f}% once better indexes are in place",
                    )
                else:
                    _reject(
                        verdicts, v, "small_share",
                        f"helps {', '.join(v.used_by)}, but that is only {v.gain_pct:.1f}% of total workload cost "
                        f"(lower --min-marginal to keep it)",
                    )
                continue
            chosen_oids.append(oid)
            current_total = new_total
            v.status, v.code = "recommended", "ok"
            v.detail = f"workload cost -{v.gain_pct:.1f}% alone, -{v.marginal_pct:.1f}% on top of earlier picks"
            if v.write_heavy:
                v.detail += "; table is write-heavy, every write will also update this index"
            verdicts.append(v)
    finally:
        db.hypo_reset(conn)

    return verdicts, baseline


def _reject(verdicts: list[Verdict], v: Verdict, code: str, detail: str) -> None:
    v.status, v.code, v.detail = "rejected", code, detail
    verdicts.append(v)


def final_costs(conn, queries: list[Query], specs: list[IndexSpec]) -> dict[str, Cost]:
    db.hypo_reset(conn)
    try:
        for s in specs:
            db.hypo_create(conn, s)
        return db.workload_costs(conn, queries)
    finally:
        db.hypo_reset(conn)
