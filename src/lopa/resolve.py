"""Find every row that belongs to one person.

Ownership rule (the part that decides what gets erased):

  1. The *principal* table holds people (usually `users`).
  2. Each table's distance to the principal is the length of the shortest chain
     of links from it to the principal. Its *owner links* are the outgoing links
     on such a shortest chain. Every branch of a polymorphic pair that reaches
     the principal also counts, because only one branch applies per row.
  3. A row is *exclusive* to the subject when every non-null owner link on it
     points at the subject or at rows exclusive to the subject. It is *shared*
     when some owner links point at the subject and others at someone else
     (a message between two users, a follow).
  4. Rows that reach the subject only through a non-owner link are someone
     else's (a reply another user wrote under the subject's review). They are
     not erased; the planner keeps their parent alive instead.
  5. Copies of the subject's identifiers anywhere else (an email copied into
     `orders.customer_email`, a phone number typed into a support ticket) are
     *mentions*.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from . import ids
from .db import Catalog, Table, ident
from .detect import Finding
from .graph import Graph, Link

BATCH = 5000
SEARCHABLE = {"email", "in_mobile", "pan", "aadhaar", "upi", "passport", "voter_id"}


@dataclass
class Subject:
    email: str | None = None
    phone: str | None = None
    pan: str | None = None
    aadhaar: str | None = None
    id: str | None = None

    def needles(self) -> dict[str, str]:
        """Normalized identifier values, keyed by validator kind."""
        out = {}
        if self.email:
            out["email"] = self.email.strip().lower()
        if self.phone:
            out["in_mobile"] = ids.normalize_mobile(self.phone) or "".join(ch for ch in self.phone if ch.isdigit())[-10:]
        if self.pan:
            out["pan"] = self.pan.strip().upper()
        if self.aadhaar:
            out["aadhaar"] = "".join(ch for ch in self.aadhaar if ch.isdigit())
        return out

    def describe(self) -> str:
        parts = [f"{k}={v}" for k, v in self.__dict__.items() if v]
        return ", ".join(parts)


@dataclass
class RowRef:
    table: str
    key: tuple  # primary key values, or every column for tables without one
    key_columns: tuple[str, ...]
    status: str  # subject | exclusive | shared | mention
    via: str
    columns: set[str] = field(default_factory=set)  # columns holding the subject's identifiers
    parents: list[tuple[str, tuple]] = field(default_factory=list)  # (table, key) via owner links

    def to_dict(self) -> dict:
        return {"table": self.table, "key": [str(k) for k in self.key], "key_columns": list(self.key_columns),
                "status": self.status, "via": self.via, "columns": sorted(self.columns)}


@dataclass
class Resolution:
    subject: Subject
    principal: str
    rows: dict[str, dict[tuple, RowRef]]
    distance: dict[str, int]
    owner_links: dict[str, list[Link]]
    warnings: list[str] = field(default_factory=list)
    identifiers: dict[str, set[str]] = field(default_factory=dict)  # kind -> normalized values

    def all_rows(self) -> list[RowRef]:
        return [r for table in self.rows.values() for r in table.values()]

    def counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for r in self.all_rows():
            out.setdefault(r.table, {}).setdefault(r.status, 0)
            out[r.table][r.status] += 1
        return out

    def subject_keys(self, table: str) -> set[tuple]:
        return {k for k, r in self.rows.get(table, {}).items() if r.status in ("subject", "exclusive")}


def _norm(value) -> str:
    return str(value)


def key_columns(table: Table) -> tuple[str, ...]:
    return table.primary_key or tuple(table.columns)


def key_select(kc: tuple[str, ...]) -> sql.Composable:
    """Key columns as Postgres renders them in text, aliased __k0, __k1, ...

    Keys are kept as text everywhere so a key read here matches the same key
    read later by the planner, whatever the column type."""
    return sql.SQL(", ").join(
        sql.SQL("{c}::text AS {a}").format(c=sql.Identifier(c), a=sql.Identifier(f"__k{i}")) for i, c in enumerate(kc)
    )


def distances(graph: Graph, principal: str) -> dict[str, int]:
    dist = {principal: 0}
    queue = deque([principal])
    while queue:
        parent = queue.popleft()
        for link in graph.incoming(parent):
            if link.child not in dist and link.child != parent:
                dist[link.child] = dist[parent] + 1
                queue.append(link.child)
    return dist


def owner_links_for(graph: Graph, dist: dict[str, int]) -> dict[str, list[Link]]:
    owners: dict[str, list[Link]] = {}
    for table, d in dist.items():
        if d == 0:
            continue
        chosen = []
        for link in graph.outgoing(table):
            if link.parent == table or link.parent not in dist:
                continue
            if dist[link.parent] == d - 1 or link.type_column:
                chosen.append(link)
        owners[table] = chosen
    return owners


def _match_principal(conn, catalog: Catalog, principal: str, findings: list[Finding], subject: Subject) -> list[tuple]:
    table = catalog.tables[principal]
    needles = subject.needles()
    clauses, params = [], []
    by_col = {f.column: f.kind for f in findings if f.table == principal}
    for col, kind in by_col.items():
        if kind not in needles:
            continue
        c = sql.Identifier(col)
        if kind == "email":
            clauses.append(sql.SQL("lower({c}) = %s").format(c=c))
        elif kind == "in_mobile":
            clauses.append(sql.SQL("right(regexp_replace({c}::text, '[^0-9]', '', 'g'), 10) = %s").format(c=c))
        elif kind == "aadhaar":
            clauses.append(sql.SQL("regexp_replace({c}::text, '[^0-9]', '', 'g') = %s").format(c=c))
        else:
            clauses.append(sql.SQL("upper({c}::text) = %s").format(c=c))
        params.append(needles[kind])
    if subject.id is not None and table.primary_key:
        clauses.append(sql.SQL("{c}::text = %s").format(c=sql.Identifier(table.primary_key[0])))
        params.append(str(subject.id))
    if not clauses:
        return []
    kc = key_columns(table)
    q = sql.SQL("SELECT {k} FROM {t} WHERE {w}").format(k=key_select(kc), t=ident(principal), w=sql.SQL(" OR ").join(clauses))
    return [tuple(r) for r in conn.execute(q, params).fetchall()]


def _chunks(items: list, size: int = BATCH):
    for i in range(0, len(items), size):
        yield items[i : i + size]


def resolve(
    conn: psycopg.Connection,
    catalog: Catalog,
    graph: Graph,
    findings: list[Finding],
    subject: Subject,
    principal: str | None = None,
    deep: bool = False,
) -> Resolution:
    principal = principal or graph.principal
    if principal is None:
        raise ValueError("no principal table: pass one (e.g. --principal users)")
    principal = catalog.table(principal).name
    dist = distances(graph, principal)
    owners = owner_links_for(graph, dist)
    res = Resolution(subject, principal, {}, dist, owners)

    ptable = catalog.tables[principal]
    pkc = key_columns(ptable)
    for key in _match_principal(conn, catalog, principal, findings, subject):
        res.rows.setdefault(principal, {})[key] = RowRef(principal, key, pkc, "subject", "matched identifier")
    if not res.rows.get(principal):
        res.warnings.append("no row in the principal table matches this subject")
        return res
    if len(res.rows[principal]) > 1:
        res.warnings.append(f"{len(res.rows[principal])} principal rows match; treating all as the same person")

    order = sorted((t for t in dist if dist[t] > 0 and owners.get(t)), key=lambda t: dist[t])
    for t in order:
        if not catalog.tables[t].primary_key:
            res.warnings.append(f"{catalog.tables[t].short} has no primary key; rows are matched on all columns")
    # Polymorphic branches can point "sideways" at tables resolved later in the
    # same pass, so repeat until nothing new turns up (two passes in practice).
    for _ in range(4):
        before = sum(len(v) for v in res.rows.values())
        for table_name in order:
            _expand(conn, catalog, res, table_name, owners[table_name])
        if sum(len(v) for v in res.rows.values()) == before:
            break

    _expand_identifiers(conn, catalog, findings, res)
    _mentions(conn, catalog, findings, res, deep)
    return res


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")


def _index(rows: dict[tuple, RowRef]) -> dict[str, RowRef]:
    return {_norm(k[0]): r for k, r in rows.items() if len(k) == 1}


def _expand(conn, catalog: Catalog, res: Resolution, table_name: str, links: list[Link]) -> None:
    """Fetch rows of `table_name` whose owner links point at rows already found, and classify them."""
    table = catalog.tables[table_name]
    kc = key_columns(table)
    wanted = list(dict.fromkeys([*(l.columns[0] for l in links), *(l.type_column for l in links if l.type_column)]))
    parents = {l.parent: _index(res.rows.get(l.parent, {})) for l in links}
    found: dict[tuple, dict] = {}
    for link in links:
        parent_keys = [k for k, r in parents[link.parent].items() if r.status in ("subject", "exclusive", "shared")]
        if not parent_keys or len(link.parent_columns) != 1:
            continue
        for chunk in _chunks(parent_keys):
            # Cast the keys to the column's own type so the index on it is used.
            col_type = table.columns[link.columns[0]].type
            where = sql.SQL("{c} = ANY(%s::{t}[])").format(c=sql.Identifier(link.columns[0]), t=sql.SQL(col_type))
            params: list = [chunk]
            if link.type_column:
                where = sql.SQL("{w} AND {tc} = ANY(%s)").format(w=where, tc=sql.Identifier(link.type_column))
                params.append(list(link.type_values))
            q = sql.SQL("SELECT {k}, {cols} FROM {t} WHERE {w}").format(
                k=key_select(kc), cols=sql.SQL(", ").join(map(sql.Identifier, wanted)), t=ident(table_name), w=where
            )
            with conn.cursor(row_factory=dict_row) as cur:
                for row in cur.execute(q, params):
                    found[tuple(row[f"__k{i}"] for i in range(len(kc)))] = row
    for key, row in found.items():
        mine = other = 0
        parent_refs: list[tuple[str, tuple]] = []
        for link in links:
            value = row.get(link.columns[0])
            if value is None:
                continue
            if link.type_column and row.get(link.type_column) not in link.type_values:
                continue
            parent = parents[link.parent].get(_norm(value))
            if parent is not None:
                parent_refs.append((parent.table, parent.key))
            if parent is not None and parent.status in ("subject", "exclusive"):
                mine += 1
            else:
                other += 1
        status = "exclusive" if mine and not other else "shared"
        via = ", ".join(f"{l.columns[0]} -> {catalog.tables[l.parent].short}" for l in links)
        ref = RowRef(table_name, key, kc, status, via, parents=parent_refs)
        old = res.rows.setdefault(table_name, {}).get(key)
        if old is not None:
            ref.columns = old.columns
        res.rows[table_name][key] = ref


def normalize(kind: str, value: str) -> str | None:
    if kind == "email":
        return value.strip().lower() if ids.email(value) else None
    if kind == "in_mobile":
        return ids.normalize_mobile(value)
    if kind == "aadhaar":
        digits = "".join(ch for ch in value if ch.isdigit())
        return digits if ids.aadhaar(digits) else None
    if kind in ("pan", "upi", "passport", "voter_id"):
        v = value.strip()
        return (v.upper() if kind != "upi" else v.lower()) if ids.VALIDATORS[kind](v) else None
    return None


def _expand_identifiers(conn, catalog: Catalog, findings: list[Finding], res: Resolution) -> None:
    """Identifiers stored on the subject's own rows (a PAN in kyc_records, a UPI id
    in payments) are searched for too, so copies of them elsewhere are found."""
    for kind, value in res.subject.needles().items():
        res.identifiers.setdefault(kind, set()).add(value)
    by_table: dict[str, list[tuple[str, str]]] = {}
    for f in findings:
        if f.kind in SEARCHABLE and f.confidence >= 0.9:
            by_table.setdefault(f.table, []).append((f.column, f.kind))
    for table_name, cols in by_table.items():
        mine = [k for k, r in res.rows.get(table_name, {}).items() if r.status in ("subject", "exclusive")]
        if not mine:
            continue
        table = catalog.tables[table_name]
        kc = key_columns(table)
        if len(kc) != 1:
            continue
        q = sql.SQL("SELECT {cols} FROM {t} WHERE {k}::text = ANY(%s)").format(
            cols=sql.SQL(", ").join(sql.SQL("{c}::text").format(c=sql.Identifier(c)) for c, _ in cols),
            t=ident(table_name), k=sql.Identifier(kc[0]))
        for chunk in _chunks([k[0] for k in mine]):
            for row in conn.execute(q, [chunk]).fetchall():
                for (col, kind), value in zip(cols, row):
                    if value and (n := normalize(kind, value)):
                        res.identifiers.setdefault(kind, set()).add(n)


def _mentions(conn, catalog: Catalog, findings: list[Finding], res: Resolution, deep: bool) -> None:
    """Copies of the subject's identifiers anywhere in the database."""
    needles = res.identifiers
    if not needles:
        return
    targets: dict[tuple[str, str], str] = {}  # (table, column) -> "exact:<kind>" | "text"
    for f in findings:
        base = f.kind.split(":", 1)[0]
        if base in SEARCHABLE and base in needles:
            targets[(f.table, f.column)] = f"exact:{base}"
        elif base == "free_text" or catalog.tables[f.table].columns[f.column].is_json or f.category == "location":
            targets.setdefault((f.table, f.column), "text")
    if deep:
        for t in catalog.tables.values():
            for c in t.columns.values():
                if c.is_text or c.is_json:
                    targets.setdefault((t.name, c.name), "text")

    for (table_name, col), mode in targets.items():
        table = catalog.tables[table_name]
        c = sql.Identifier(col)
        clauses, params = [], []
        if mode.startswith("exact:"):
            kind = mode.split(":", 1)[1]
            values = sorted(needles[kind])
            if kind == "email":
                clauses.append(sql.SQL("lower({c}::text) = ANY(%s)").format(c=c))
            elif kind in ("in_mobile", "aadhaar"):
                width = 10 if kind == "in_mobile" else 12
                clauses.append(sql.SQL("right(regexp_replace({c}::text, '[^0-9]', '', 'g'), %s) = ANY(%s)").format(c=c))
                params.append(width)
            elif kind == "upi":
                clauses.append(sql.SQL("lower({c}::text) = ANY(%s)").format(c=c))
            else:
                clauses.append(sql.SQL("upper({c}::text) = ANY(%s)").format(c=c))
            params.append(values)
        else:
            for kind, values in needles.items():
                for value in sorted(values):
                    if kind in ("in_mobile", "aadhaar"):
                        clauses.append(sql.SQL("regexp_replace({c}::text, '[^0-9]', '', 'g') LIKE %s").format(c=c))
                    else:
                        clauses.append(sql.SQL("{c}::text ILIKE %s").format(c=c))
                    params.append("%" + _like_escape(value) + "%")
        kc = key_columns(table)
        q = sql.SQL("SELECT {k} FROM {t} WHERE {w} LIMIT 100000").format(
            k=key_select(kc), t=ident(table_name), w=sql.SQL(" OR ").join(clauses)
        )
        for row in conn.execute(q, params).fetchall():
            key = tuple(row)
            existing = res.rows.setdefault(table_name, {}).get(key)
            if existing is None:
                existing = RowRef(table_name, key, kc, "mention", f"copy of identifier in {col}")
                res.rows[table_name][key] = existing
            existing.columns.add(col)
