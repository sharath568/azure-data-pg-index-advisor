"""SQL parsing helpers built on pglast (the real PostgreSQL parser)."""

from __future__ import annotations

from dataclasses import dataclass, field

from pglast import ast, parse_sql
from pglast.enums import A_Expr_Kind, SortByDir
from pglast.parser import ParseError, normalize
from pglast.stream import RawStream
from pglast.visitors import Visitor

HYPOPG_METHODS = {"btree", "brin", "hash", "bloom"}


class ProposalRejected(Exception):
    """Raised when a proposed statement fails a safety gate. `code` is stable for tests and reports."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class IndexSpec:
    """A parsed, re-rendered CREATE INDEX. `sql` never contains anything the parser did not produce."""

    schema: str | None
    table: str
    method: str
    keys: tuple[str, ...]  # rendered key expressions, e.g. ("customer_id", "created_at DESC", "lower(email)")
    include: tuple[str, ...]
    where: str | None
    unique: bool
    sql: str  # canonical CREATE INDEX (no name, no CONCURRENTLY)

    @property
    def qualified_table(self) -> str:
        return f"{self.schema}.{self.table}" if self.schema else self.table

    def plain_key_columns(self) -> tuple[str, ...]:
        """Key columns without sort options; expressions are kept as written."""
        out = []
        for k in self.keys:
            for suffix in (" DESC NULLS LAST", " DESC NULLS FIRST", " ASC NULLS LAST", " ASC NULLS FIRST",
                           " DESC", " ASC", " NULLS FIRST", " NULLS LAST"):
                if k.endswith(suffix):
                    k = k[: -len(suffix)]
                    break
            out.append(k)
        return tuple(out)

    def concurrently_sql(self, name: str) -> str:
        body = self.sql[len("CREATE INDEX "):] if not self.unique else self.sql[len("CREATE UNIQUE INDEX "):]
        prefix = "CREATE UNIQUE INDEX" if self.unique else "CREATE INDEX"
        return f"{prefix} CONCURRENTLY IF NOT EXISTS {name} {body}"


def _render(node) -> str:
    return RawStream()(node)


def parse_index_proposal(text: str) -> IndexSpec:
    """Gate 1 (safety): accept exactly one CREATE INDEX statement, nothing else.

    The statement is re-rendered from the parse tree, so whatever reaches the database
    is what the PostgreSQL grammar understood, not the raw model output.
    """
    if not text or not text.strip():
        raise ProposalRejected("empty", "empty proposal")
    try:
        stmts = parse_sql(text)
    except ParseError as e:
        raise ProposalRejected("parse_error", f"not valid SQL: {e}") from None
    if len(stmts) != 1:
        raise ProposalRejected("multi_statement", f"expected 1 statement, got {len(stmts)}")
    stmt = stmts[0].stmt
    if not isinstance(stmt, ast.IndexStmt):
        raise ProposalRejected("not_create_index", f"only CREATE INDEX is allowed, got {type(stmt).__name__}")
    method = (stmt.accessMethod or "btree").lower()
    if method not in HYPOPG_METHODS:
        raise ProposalRejected(
            "unverifiable_method",
            f"'{method}' indexes cannot be simulated by hypopg, so the benefit cannot be proven here",
        )
    if stmt.tableSpace:
        raise ProposalRejected("tablespace", "TABLESPACE is not allowed in proposals")

    keys = tuple(_render_index_elem(p) for p in stmt.indexParams)
    include = tuple(_render_index_elem(p) for p in (stmt.indexIncludingParams or ()))
    where = _render(stmt.whereClause) if stmt.whereClause is not None else None

    # Canonical, unnamed, non-concurrent form for hypopg and for transactional verification.
    canon = ast.IndexStmt(
        relation=stmt.relation,
        accessMethod=method,
        indexParams=stmt.indexParams,
        indexIncludingParams=stmt.indexIncludingParams,
        whereClause=stmt.whereClause,
        unique=stmt.unique,
    )
    sql = _render(canon)
    if method != "btree" and " USING " not in sql:
        sql = sql.replace(" (", f" USING {method} (", 1)
    return IndexSpec(
        schema=stmt.relation.schemaname,
        table=stmt.relation.relname,
        method=method,
        keys=keys,
        include=include,
        where=where,
        unique=bool(stmt.unique),
        sql=sql,
    )


def _render_index_elem(p: ast.IndexElem) -> str:
    base = p.name if p.name else f"({_render(p.expr)})" if not isinstance(p.expr, ast.FuncCall) else _render(p.expr)
    if p.ordering == SortByDir.SORTBY_DESC:
        base += " DESC"
    if p.nulls_ordering == 1:
        base += " NULLS FIRST"
    elif p.nulls_ordering == 2:
        base += " NULLS LAST"
    return base


def redact(sql: str) -> str:
    """Replace literals with $n placeholders before a query is shown to a model."""
    try:
        return normalize(sql)
    except ParseError:
        return sql


def split_workload(text: str) -> list[str]:
    from pglast.parser import split

    return [s.strip() for s in split(text) if s.strip()]


@dataclass
class QueryShape:
    """Columns a query filters, joins, sorts or groups on, per table alias. Used by the heuristic proposer."""

    tables: dict[str, str] = field(default_factory=dict)  # alias -> table
    eq: dict[str, list[str]] = field(default_factory=dict)  # table -> columns used with =
    rng: dict[str, list[str]] = field(default_factory=dict)  # table -> columns used with < > BETWEEN
    expr_eq: dict[str, list[str]] = field(default_factory=dict)  # table -> expressions like lower(email)
    join: dict[str, list[str]] = field(default_factory=dict)
    order: dict[str, list[tuple[str, bool]]] = field(default_factory=dict)  # (col, desc)
    const_eq: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # (col, literal sql)


def _add(d, k, v):
    lst = d.setdefault(k, [])
    if v not in lst:
        lst.append(v)


class _ShapeVisitor(Visitor):
    def __init__(self, shape: QueryShape):
        super().__init__()
        self.shape = shape

    def visit_RangeVar(self, ancestors, node):
        alias = node.alias.aliasname if node.alias else node.relname
        self.shape.tables[alias] = node.relname
        if node.relname not in self.shape.tables:
            self.shape.tables[node.relname] = node.relname


def _colref(node, shape: QueryShape) -> tuple[str, str] | None:
    if not isinstance(node, ast.ColumnRef):
        return None
    parts = [f.sval for f in node.fields if isinstance(f, ast.String)]
    if len(parts) == 2:
        return shape.tables.get(parts[0], parts[0]), parts[1]
    if len(parts) == 1:
        real = [t for a, t in shape.tables.items() if a == t]
        if len(set(real)) == 1:
            return real[0], parts[0]
        return "?", parts[0]
    return None


def _is_const(node) -> bool:
    return isinstance(node, (ast.A_Const, ast.ParamRef, ast.TypeCast, ast.FuncCall, ast.A_Expr)) and not isinstance(
        node, ast.ColumnRef
    )


def query_shape(sql: str) -> QueryShape:
    stmt = parse_sql(sql)[0].stmt
    shape = QueryShape()
    _ShapeVisitor(shape)(stmt)

    class W(Visitor):
        def visit_A_Expr(self, ancestors, node):
            if node.kind == A_Expr_Kind.AEXPR_OP and node.name:
                op = node.name[0].sval
                left, right = node.lexpr, node.rexpr
                lc, rc = _colref(left, shape), _colref(right, shape)
                if lc and rc and op == "=":
                    _add(shape.join, lc[0], lc[1])
                    _add(shape.join, rc[0], rc[1])
                    return
                col, other = (lc, right) if lc else (rc, left) if rc else (None, None)
                if col and _is_const(other):
                    if op == "=":
                        _add(shape.eq, col[0], col[1])
                        if isinstance(other, ast.A_Const):
                            _add(shape.const_eq, col[0], (col[1], _render(other)))
                    elif op in ("<", ">", "<=", ">="):
                        _add(shape.rng, col[0], col[1])
                    return
                if op == "=" and isinstance(left, ast.FuncCall) and _is_const(right):
                    args = left.args or ()
                    if len(args) == 1 and (c := _colref(args[0], shape)):
                        _add(shape.expr_eq, c[0], _render(left).replace(_render(args[0]), c[1]))
            elif node.kind == A_Expr_Kind.AEXPR_BETWEEN:
                if c := _colref(node.lexpr, shape):
                    _add(shape.rng, c[0], c[1])
            elif node.kind == A_Expr_Kind.AEXPR_IN:
                if c := _colref(node.lexpr, shape):
                    _add(shape.eq, c[0], c[1])

        def visit_SortBy(self, ancestors, node):
            if c := _colref(node.node, shape):
                _add(shape.order, c[0], (c[1], node.sortby_dir == SortByDir.SORTBY_DESC))

    W()(stmt)
    return shape


def tables_in(sql: str) -> set[str]:
    shape = QueryShape()
    _ShapeVisitor(shape)(parse_sql(sql)[0].stmt)
    return set(shape.tables.values())
