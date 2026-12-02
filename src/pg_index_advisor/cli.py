from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import db, report
from .advisor import Settings, evaluate, final_costs
from .db import Query
from .proposers import make_proposer
from .sqlparse import split_workload


def load_workload(args, conn) -> list[Query]:
    if args.workload:
        stmts = split_workload(Path(args.workload).read_text())
        return [Query(id=f"q{i}", sql=s, generic="$1" in s) for i, s in enumerate(stmts, 1)]
    return db.workload_from_pg_stat_statements(conn, top=args.top)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="pg-index-advisor",
        description="AI suggests indexes; hypopg proves them. Nothing is created on your database.",
    )
    ap.add_argument("--dsn", default="", help="libpq connection string (or use PGHOST/PGUSER/... env vars)")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--workload", help="SQL file of queries to optimise")
    src.add_argument("--from-pg-stat-statements", action="store_true", help="use top queries from pg_stat_statements")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--proposer", default="heuristic", help="heuristic | llm | file:<path.json|.sql>")
    ap.add_argument("--model", help="model or Azure OpenAI deployment name for --proposer llm")
    ap.add_argument("--min-query-gain", type=float, default=20.0)
    ap.add_argument("--min-marginal", type=float, default=1.0)
    ap.add_argument("--max-index-mb", type=float)
    ap.add_argument(
        "--verify-real", action="store_true",
        help="build the picks inside a transaction, time with EXPLAIN ANALYZE, roll back (DEV COPIES ONLY)",
    )
    ap.add_argument("--out", default="out")
    ap.add_argument("--show-context", action="store_true", help="print exactly what the model would see, then exit")
    args = ap.parse_args(argv)
    if not args.workload and not args.from_pg_stat_statements:
        ap.error("give --workload FILE or --from-pg-stat-statements")

    conn = db.connect(args.dsn)
    db.ensure_hypopg(conn)
    queries = load_workload(args, conn)
    if not queries:
        print("No queries found.", file=sys.stderr)
        return 1
    context = db.schema_context(conn, queries)
    if args.show_context:
        print(json.dumps(context, indent=2, default=str))
        return 0

    proposer = make_proposer(args.proposer, args.model)
    proposals = proposer.propose(queries, context)
    settings = Settings(args.min_query_gain, args.min_marginal, args.max_index_mb)
    verdicts, baseline = evaluate(conn, queries, proposals, settings)
    rec = [v for v in verdicts if v.status == "recommended"]
    final = final_costs(conn, queries, [v.spec for v in rec])
    real = db.verify_real(conn, queries, [v.spec for v in rec]) if args.verify_real and rec else None

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    md = report.to_markdown(queries, verdicts, baseline, final, proposer.name, real)
    (out / "report.md").write_text(md)
    (out / "recommended.sql").write_text(report.to_sql(rec))
    (out / "verdicts.json").write_text(report.to_json(verdicts))
    if getattr(proposer, "raw_response", None):
        (out / "model_response.json").write_text(proposer.raw_response)
    print(md)
    print(f"Wrote {out}/report.md, recommended.sql, verdicts.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
