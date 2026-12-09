"""Turn decisions into an ordered list of operations.

Safety rules the planner enforces:
  * A row is only deleted if nothing that stays behind points at it. If a kept
    invoice, someone else's reply or any other surviving row references it, the
    row becomes a *tombstone*: it stays, but every personal-data column on it is
    scrubbed. This is what stops ON DELETE CASCADE from deleting other people's
    data and stops kept records from dangling.
  * Deletes run child-first, so foreign keys never block them.
  * NOT NULL and UNIQUE columns get a per-row placeholder instead of NULL.
  * The plan file holds row keys and column names, never the subject's
    identifiers. The executor re-derives everything and refuses to run if the
    result differs from the reviewed plan.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

import psycopg
from psycopg import sql

from . import __version__
from .db import Catalog, Table, ident
from .detect import Finding
from .graph import Graph, Link
from .policy import Decision
from .resolve import Resolution

TOMBSTONE_NOTE = "kept as a tombstone: other rows that stay still point at it"


@dataclass
class Operation:
    op: str  # scrub | redact | delete
    table: str
    key_columns: list[str]
    keys: list[list[str]]
    columns: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"op": self.op, "table": self.table, "key_columns": self.key_columns,
                "keys": self.keys, "columns": self.columns}


@dataclass
class Plan:
    id: str
    created_at: str
    subject_hmac: str
    database: str
    operations: list[Operation]
    decisions: list[Decision]
    snapshot: dict  # findings + links used, so the executor sees the same scan
    rules: dict
    warnings: list[str] = field(default_factory=list)
    lopa_version: str = __version__

    def summary(self) -> dict:
        actions: dict[str, int] = {}
        for d in self.decisions:
            actions[d.action] = actions.get(d.action, 0) + 1
        ops: dict[str, int] = {}
        for o in self.operations:
            ops[o.op] = ops.get(o.op, 0) + len(o.keys)
        return {"decisions": actions, "rows_by_operation": ops,
                "tables": len({d.table for d in self.decisions}),
                "review": sum(1 for d in self.decisions if d.action == "review")}

    def body(self) -> dict:
        """The part of the plan that the hash covers: what will change, and why."""
        return {
            "subject_hmac": self.subject_hmac,
            "database": self.database,
            "operations": [o.to_dict() for o in self.operations],
            "decisions": [d.to_dict() for d in sorted(self.decisions, key=lambda d: (d.table, d.key))],
        }

    @property
    def hash(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True, default=str).encode()).hexdigest()

    def to_dict(self) -> dict:
        return {
            "format": "lopa-plan/1", "id": self.id, "created_at": self.created_at, "hash": self.hash,
            "lopa_version": self.lopa_version, "rules": self.rules, "summary": self.summary(),
            "warnings": self.warnings, "snapshot": self.snapshot, **self.body(),
        }


def subject_hmac(key: bytes, identifiers: dict[str, set[str]]) -> str:
    canon = json.dumps({k: sorted(v) for k, v in sorted(identifiers.items())}, sort_keys=True)
    return hmac.new(key, canon.encode(), hashlib.sha256).hexdigest()


def snapshot(findings: list[Finding], graph: Graph) -> dict:
    return {
        "principal": graph.principal,
        "findings": [{k: v for k, v in f.to_dict().items() if k != "example"} for f in findings],
        "links": [l.to_dict() for l in graph.links],
    }


def _parent_match(parent: Table, alias: str, keys: list[tuple]) -> tuple[sql.Composable, list]:
    """WHERE clause picking `keys` (text tuples) out of the parent table."""
    pk = parent.primary_key or tuple(parent.columns)
    if len(pk) == 1 and parent.primary_key:
        return (sql.SQL("{a}.{c} = ANY(%s::{t}[])").format(a=sql.Identifier(alias), c=sql.Identifier(pk[0]),
                                                           t=sql.SQL(parent.columns[pk[0]].type)), [[k[0] for k in keys]])
    cols = sql.SQL(", ").join(sql.SQL("{a}.{c}::text").format(a=sql.Identifier(alias), c=sql.Identifier(c)) for c in pk)
    arrays = sql.SQL(", ").join(sql.SQL("%s::text[]") for _ in pk)
    return (sql.SQL("({cols}) IN (SELECT * FROM unnest({a}))").format(cols=cols, a=arrays),
            [[k[i] for k in keys] for i in range(len(pk))])


def _referenced_from_outside(conn, catalog: Catalog, graph: Graph, table: str,
                             keys: set[tuple], keep_out: dict[str, set[tuple]]) -> dict[tuple, list[str]]:
    """Rows in `keys` that some row *not being deleted* points at, with the link that does it.

    Every incoming link counts: single-column, composite, and links to a unique
    column rather than the primary key. Any of them can carry ON DELETE CASCADE
    into someone else's rows, so none may be skipped."""
    hits: dict[tuple, list[str]] = {}
    parent = catalog.tables[table]
    ppk = parent.primary_key or tuple(parent.columns)
    for link in graph.incoming(table):
        child = catalog.tables[link.child]
        ckc = child.primary_key or tuple(child.columns)
        on = sql.SQL(" AND ").join(
            sql.SQL("c.{cc} = p.{pc}").format(cc=sql.Identifier(cc), pc=sql.Identifier(pc))
            for cc, pc in zip(link.columns, link.parent_columns))
        where, params = _parent_match(parent, "p", list(keys))
        if link.type_column:
            where = sql.SQL("{w} AND c.{tc} = ANY(%s)").format(w=where, tc=sql.Identifier(link.type_column))
            params.append(list(link.type_values))
        q = sql.SQL("SELECT {pk}, {ck} FROM {child} c JOIN {parent} p ON {on} WHERE {w}").format(
            pk=sql.SQL(", ").join(sql.SQL("p.{c}::text").format(c=sql.Identifier(c)) for c in ppk),
            ck=sql.SQL(", ").join(sql.SQL("c.{c}::text").format(c=sql.Identifier(c)) for c in ckc),
            child=ident(child.name), parent=ident(parent.name), on=on, w=where)
        going = keep_out.get(child.name, set())
        n = len(ppk)
        for row in conn.execute(q, params).fetchall():
            pkey, ckey = tuple(row[:n]), tuple(row[n:])
            if child.name == table and ckey == pkey:
                continue  # a row pointing at itself
            if ckey not in going:
                hits.setdefault(pkey, []).append(f"{child.short}.{'+'.join(link.columns)}")
    return hits


def _delete_order(graph: Graph, tables: set[str]) -> list[str]:
    """Children before parents (Kahn's algorithm on the link graph)."""
    parents_of: dict[str, set[str]] = {t: set() for t in tables}
    for l in graph.links:
        if l.child in tables and l.parent in tables and l.child != l.parent:
            parents_of[l.child].add(l.parent)
    children_left = {t: {c for c in tables if t in parents_of[c]} for t in tables}
    order, ready = [], sorted(t for t in tables if not children_left[t])
    while ready:
        t = ready.pop(0)
        order.append(t)
        for p in sorted(parents_of[t]):
            children_left[p].discard(t)
            if not children_left[p] and p not in order and p not in ready:
                ready.append(p)
    order += sorted(tables - set(order))  # cycles: leave to the database's end-of-statement checks
    return order


def build(
    conn: psycopg.Connection,
    catalog: Catalog,
    graph: Graph,
    findings: list[Finding],
    res: Resolution,
    decisions: list[Decision],
    key: bytes,
    rules_meta: dict,
) -> Plan:
    pii_cols: dict[str, list[str]] = {}
    for f in findings:
        if f.confidence >= 0.6:
            pii_cols.setdefault(f.table, []).append(f.column)

    to_delete: dict[str, set[tuple]] = {}
    for d in decisions:
        if d.action == "delete":
            to_delete.setdefault(d.table, set()).add(d.key)

    warnings = list(res.warnings) + list(graph.warnings)
    # Deleting a row that a surviving row points at would cascade into it or leave
    # it dangling. Turn such deletes into tombstones until nothing changes.
    changed = True
    while changed:
        changed = False
        for table, keys in list(to_delete.items()):
            if not keys:
                continue
            blocked = _referenced_from_outside(conn, catalog, graph, table, keys, to_delete)
            for k, via in blocked.items():
                if k in keys:
                    keys.discard(k)
                    changed = True
                    for d in decisions:
                        if d.table == table and d.key == k and d.action == "delete":
                            d.action = "scrub"
                            d.scrub_columns = sorted(pii_cols.get(table, []))
                            d.note = f"{TOMBSTONE_NOTE} ({', '.join(sorted(set(via))[:3])})"

    ops: list[Operation] = []
    # 1. Scrubs and redactions: column changes on rows that stay.
    groups: dict[tuple[str, str, tuple[str, ...]], list[Decision]] = {}
    for d in decisions:
        cols: tuple[str, ...] = ()
        if d.action in ("scrub", "retain") and d.scrub_columns:
            groups.setdefault((d.table, "scrub", tuple(d.scrub_columns)), []).append(d)
        if d.action in ("redact", "keep_for_other", "retain") and d.redact_columns:
            cols = tuple(c for c in d.redact_columns if c not in d.scrub_columns)
            if cols:
                groups.setdefault((d.table, "redact", cols), []).append(d)
    for (table, op, cols), ds in sorted(groups.items()):
        ops.append(Operation(op, table, list(ds[0].key_columns), sorted([list(d.key) for d in ds]), list(cols)))

    # 2. Deletes, children first.
    for table in _delete_order(graph, {t for t, k in to_delete.items() if k}):
        kc = catalog.tables[table].primary_key or tuple(catalog.tables[table].columns)
        ops.append(Operation("delete", table, list(kc), sorted(list(k) for k in to_delete[table])))

    for d in decisions:
        if d.action == "review":
            warnings.append(f"{catalog.tables[d.table].short} {list(d.key)} needs review: {d.note}")

    return Plan(
        id=str(uuid.uuid4()),
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        subject_hmac=subject_hmac(key, res.identifiers),
        database=_fingerprint(conn),
        operations=ops,
        decisions=decisions,
        snapshot=snapshot(findings, graph),
        rules=rules_meta,
        warnings=sorted(set(warnings)),
    )


def _fingerprint(conn: psycopg.Connection) -> str:
    name, = conn.execute("SELECT current_database()").fetchone()
    return name


def placeholder(table: Table, column: str, row_key: sql.Composable) -> sql.Composable:
    """Value written into a scrubbed column: NULL when allowed, else a typed stand-in.

    Unique columns get a per-row value derived from `row_key` (an SQL expression
    over the row's key) so the constraint still holds.
    """
    col = table.columns[column]
    unique = is_unique(table, column)
    if col.nullable and not unique:
        return sql.NULL
    t = sql.SQL(col.type)
    tag = sql.SQL("substr(md5({k}), 1, 12)").format(k=row_key)
    if col.is_text:
        if "email" in column.lower():
            return sql.SQL("'erased-' || {tag} || '@erased.invalid'").format(tag=tag)
        return sql.SQL("'erased-' || {tag}").format(tag=tag) if unique else sql.Literal("erased")
    if col.is_json or col.type.endswith("[]"):
        return sql.SQL("'{{}}'::{t}").format(t=t)
    if col.type == "date" or col.type.startswith("timestamp"):
        return sql.SQL("'1900-01-01'::{t}").format(t=t)
    if col.type in ("smallint", "integer", "bigint", "numeric", "real", "double precision"):
        if unique:
            return sql.SQL("(-1 * ('x' || substr(md5({k}), 1, 7))::bit(28)::int)::{t}").format(k=row_key, t=t)
        return sql.SQL("0::{t}").format(t=t)
    if col.type == "uuid":
        return sql.SQL("md5({k})::uuid").format(k=row_key)
    if col.type == "inet":
        return sql.SQL("'0.0.0.0'::inet")
    return sql.NULL


def to_dict(plan: Plan) -> dict:
    return plan.to_dict()


def save(plan: Plan, path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(plan.to_dict(), fh, indent=2, default=str)


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    if doc.get("format") != "lopa-plan/1":
        raise ValueError(f"{path} is not a lopa plan")
    return doc


def is_unique(table: Table, column: str) -> bool:
    return any(u == (column,) for u in table.unique) or table.primary_key == (column,)


def serialize_date(v) -> str | None:
    return v.isoformat() if isinstance(v, (date, datetime)) else v
