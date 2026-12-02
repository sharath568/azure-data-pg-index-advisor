"""Where index ideas come from. None of these touch the database; the gates decide."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .advisor import Proposal
from .db import Query
from .sqlparse import query_shape, split_workload

SYSTEM_PROMPT = """You are a senior PostgreSQL performance engineer.
You get a schema summary (columns, types, row counts, n_distinct, null_frac, correlation,
existing indexes, write activity) and a workload of queries with literals replaced by $n.

Propose CREATE INDEX statements that would make the workload cheaper.
Use what PostgreSQL offers: multi-column btree in the right column order (equality first,
then range/sort), DESC keys for ORDER BY ... DESC, partial indexes (WHERE) for selective
fixed predicates, expression indexes (e.g. lower(email)), INCLUDE columns for index-only
scans, BRIN for large append-only time columns with high correlation.

Rules:
- Output ONLY JSON: {"indexes": [{"sql": "CREATE INDEX ...", "why": "...", "queries": ["q1"]}]}
- One CREATE INDEX per item. No names needed. No CONCURRENTLY. No other statements.
- Do not repeat an existing index. Prefer fewer, broader indexes. At most 8 items.
- Do not index low-selectivity columns on their own.
"""


class HeuristicProposer:
    """A plain, rules-based baseline so the tool works with no model and CI is deterministic."""

    name = "heuristic"

    def propose(self, queries: list[Query], context: dict) -> list[Proposal]:
        out: dict[str, Proposal] = {}

        def add(sql: str, why: str):
            out.setdefault(sql, Proposal(sql=sql, why=why, source=self.name))

        for q in queries:
            try:
                s = query_shape(q.sql)
            except Exception:
                continue
            real = {t for t in s.tables.values() if t in context.get("tables", {})}
            for t in real:
                schema = context["tables"][t].get("schema")
                qt = f"{schema}.{t}" if schema and schema != "public" else t
                eq = s.eq.get(t, [])
                rng = s.rng.get(t, [])
                order = s.order.get(t, [])
                keys = list(eq)
                tail = None
                if order:
                    col, desc = order[0]
                    tail = f"{col} DESC" if desc else col
                elif rng:
                    tail = rng[0]
                if tail and tail.split()[0] not in keys:
                    keys.append(tail)
                if keys:
                    add(f"CREATE INDEX ON {qt} ({', '.join(keys)})", f"{q.id}: filter/sort columns")
                for j in s.join.get(t, []):
                    add(f"CREATE INDEX ON {qt} ({j})", f"{q.id}: join column")
                for e in s.expr_eq.get(t, []):
                    add(f"CREATE INDEX ON {qt} (({e}))", f"{q.id}: expression in WHERE")
        return list(out.values())


class FileProposer:
    """Replay proposals saved earlier (a model's JSON answer, or a .sql file of CREATE INDEX lines)."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.name = f"file:{self.path.name}"

    def propose(self, queries: list[Query], context: dict) -> list[Proposal]:
        text = self.path.read_text()
        if self.path.suffix == ".json":
            return parse_model_json(text, self.name)
        # .sql: keep each statement exactly as written (including bad ones) so the gates see them.
        return [Proposal(sql=s, source=self.name) for s in _raw_statements(text)]


def _raw_statements(text: str) -> list[str]:
    try:
        return split_workload(text)
    except Exception:
        return [s.strip() for s in text.split(";") if s.strip()]


def parse_model_json(text: str, source: str) -> list[Proposal]:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return []
    data = json.loads(m.group(0))
    return [
        Proposal(sql=str(i.get("sql", "")), why=str(i.get("why", "")), source=source)
        for i in data.get("indexes", [])
    ]


class LLMProposer:
    """Azure OpenAI (AZURE_OPENAI_ENDPOINT + AZURE_OPENAI_DEPLOYMENT) or any OpenAI-compatible
    endpoint (OPENAI_BASE_URL / OPENAI_API_KEY / --model). Sees schema stats and redacted SQL only."""

    def __init__(self, model: str | None = None, client=None):
        self.client = client
        self.model = model or os.getenv("AZURE_OPENAI_DEPLOYMENT") or os.getenv("OPENAI_MODEL") or "gpt-5-mini"
        self.name = f"llm:{self.model}"
        self.raw_response: str | None = None

    def _client(self):
        if self.client is not None:
            return self.client
        from openai import AzureOpenAI, OpenAI

        if os.getenv("AZURE_OPENAI_ENDPOINT"):
            if os.getenv("AZURE_OPENAI_API_KEY"):
                return AzureOpenAI(api_version=os.getenv("OPENAI_API_VERSION", "2024-10-21"))
            from azure.identity import DefaultAzureCredential, get_bearer_token_provider

            tp = get_bearer_token_provider(DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default")
            return AzureOpenAI(azure_ad_token_provider=tp, api_version=os.getenv("OPENAI_API_VERSION", "2024-10-21"))
        return OpenAI()

    def propose(self, queries: list[Query], context: dict) -> list[Proposal]:
        msg = json.dumps(context, indent=1, default=str)
        resp = self._client().chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": msg}],
            response_format={"type": "json_object"},
        )
        self.raw_response = resp.choices[0].message.content or ""
        return parse_model_json(self.raw_response, self.name)


def make_proposer(spec: str, model: str | None = None):
    if spec == "heuristic":
        return HeuristicProposer()
    if spec == "llm":
        return LLMProposer(model=model)
    if spec.startswith("file:"):
        return FileProposer(spec[5:])
    raise SystemExit(f"unknown proposer {spec!r} (use heuristic, llm, or file:<path>)")
