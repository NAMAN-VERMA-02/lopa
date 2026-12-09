"""Read a Postgres catalog: tables, columns, keys, foreign keys, indexes.

Every query here is read-only. Names are always quoted with psycopg.sql so a
table called `order` or `"Weird Name"` works and nothing is string-pasted.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

SYSTEM_SCHEMAS = ("pg_catalog", "information_schema", "pg_toast")

# Postgres confdeltype codes for ON DELETE.
ON_DELETE = {"a": "no action", "r": "restrict", "c": "cascade", "n": "set null", "d": "set default"}


@dataclass
class Column:
    name: str
    type: str
    nullable: bool
    is_text: bool
    is_json: bool


@dataclass
class ForeignKey:
    name: str
    table: str
    columns: tuple[str, ...]
    ref_table: str
    ref_columns: tuple[str, ...]
    on_delete: str


@dataclass
class Table:
    name: str  # schema-qualified, e.g. "public.users"
    columns: dict[str, Column] = field(default_factory=dict)
    primary_key: tuple[str, ...] = ()
    unique: list[tuple[str, ...]] = field(default_factory=list)
    est_rows: int = 0
    indexed_leading: set[str] = field(default_factory=set)

    @property
    def short(self) -> str:
        return self.name.split(".", 1)[1] if self.name.startswith("public.") else self.name


@dataclass
class Catalog:
    tables: dict[str, Table]
    foreign_keys: list[ForeignKey]

    def table(self, name: str) -> Table:
        if name in self.tables:
            return self.tables[name]
        if f"public.{name}" in self.tables:
            return self.tables[f"public.{name}"]
        raise KeyError(f"no table named {name!r}")


def ident(qualified: str) -> sql.Composable:
    schema, _, name = qualified.partition(".")
    return sql.Identifier(schema, name)


def connect(dsn: str, read_only: bool = True) -> psycopg.Connection:
    """Read-only connections run in autocommit with every transaction forced
    read-only, so nothing lopa reads can hold locks or change data. Writable
    connections are left for the executor to manage as one transaction."""
    if not read_only:
        return psycopg.connect(dsn, autocommit=False)
    conn = psycopg.connect(dsn, autocommit=True)
    conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
    return conn


def load_catalog(conn: psycopg.Connection, schemas: list[str] | None = None) -> Catalog:
    schema_filter = sql.SQL("n.nspname = ANY(%(schemas)s)") if schemas else sql.SQL(
        "n.nspname <> ALL(%(system)s) AND n.nspname NOT LIKE 'pg_temp%%'"
    )
    params = {"schemas": schemas, "system": list(SYSTEM_SCHEMAS)}
    tables: dict[str, Table] = {}

    rows = conn.execute(
        sql.SQL(
            """
            SELECT n.nspname || '.' || c.relname, greatest(c.reltuples, 0)::bigint
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition AND {f}
            ORDER BY 1
            """
        ).format(f=schema_filter),
        params,
    ).fetchall()
    for name, est in rows:
        tables[name] = Table(name=name, est_rows=est)

    for tname, col, typ, notnull, category in conn.execute(
        sql.SQL(
            """
            SELECT n.nspname || '.' || c.relname, a.attname,
                   format_type(a.atttypid, a.atttypmod), a.attnotnull, t.typcategory
            FROM pg_attribute a
            JOIN pg_class c ON c.oid = a.attrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_type t ON t.oid = a.atttypid
            WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
              AND a.attnum > 0 AND NOT a.attisdropped AND {f}
            ORDER BY c.relname, a.attnum
            """
        ).format(f=schema_filter),
        params,
    ):
        if tname in tables:
            tables[tname].columns[col] = Column(
                name=col,
                type=typ,
                nullable=not notnull,
                is_text=category == "S",
                is_json=typ in ("json", "jsonb"),
            )

    fks: list[ForeignKey] = []
    for cname, tname, contype, cols, rtable, rcols, deltype in conn.execute(
        sql.SQL(
            """
            SELECT con.conname, n.nspname || '.' || c.relname, con.contype,
                   ARRAY(SELECT a.attname FROM unnest(con.conkey) WITH ORDINALITY k(attnum, i)
                         JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                         ORDER BY k.i),
                   rn.nspname || '.' || rc.relname,
                   ARRAY(SELECT a.attname FROM unnest(con.confkey) WITH ORDINALITY k(attnum, i)
                         JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
                         ORDER BY k.i),
                   con.confdeltype
            FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_class rc ON rc.oid = con.confrelid
            LEFT JOIN pg_namespace rn ON rn.oid = rc.relnamespace
            WHERE con.contype IN ('p', 'u', 'f') AND {f}
            ORDER BY 1
            """
        ).format(f=schema_filter),
        params,
    ):
        table = tables.get(tname)
        if table is None:
            continue
        if contype == "p":
            table.primary_key = tuple(cols)
        elif contype == "u":
            table.unique.append(tuple(cols))
        elif rtable in tables:
            fks.append(
                ForeignKey(cname, tname, tuple(cols), rtable, tuple(rcols), ON_DELETE.get(deltype, deltype))
            )

    for tname, col in conn.execute(
        sql.SQL(
            """
            SELECT n.nspname || '.' || c.relname, a.attname
            FROM pg_index i
            JOIN pg_class c ON c.oid = i.indrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = i.indkey[0]
            WHERE {f}
            """
        ).format(f=schema_filter),
        params,
    ):
        if tname in tables:
            tables[tname].indexed_leading.add(col)

    return Catalog(tables=tables, foreign_keys=fks)


def sample_rows(conn: psycopg.Connection, table: Table, limit: int = 200) -> list[dict[str, str | None]]:
    """Up to `limit` rows, every column cast to text (long values cut to 2,000 chars).

    Small tables are read in full. Big ones use a Bernoulli sample so the rows
    are not all from the first pages written.
    """
    if not table.columns:
        return []
    cols = sql.SQL(", ").join(
        sql.SQL("left({c}::text, 2000) AS {c}").format(c=sql.Identifier(c)) for c in table.columns
    )
    if table.est_rows > limit * 4:
        pct = min(100.0, 100.0 * limit * 3 / table.est_rows)
        q = sql.SQL("SELECT {cols} FROM {t} TABLESAMPLE BERNOULLI ({p}) LIMIT {n}").format(
            cols=cols, t=ident(table.name), p=sql.Literal(pct), n=sql.Literal(limit)
        )
    else:
        q = sql.SQL("SELECT {cols} FROM {t} LIMIT {n}").format(cols=cols, t=ident(table.name), n=sql.Literal(limit))
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(q).fetchall()
    return rows


def fetch_by_keys(
    conn: psycopg.Connection, table: Table, key_columns: list[str], keys: list[tuple], columns: list[str]
) -> dict[tuple, tuple]:
    """`columns` of the rows whose key is in `keys`. Keys compare as text, so a
    key read as an int matches a bigint column and tables without a primary key
    (keyed on every column) still work."""
    out: dict[tuple, tuple] = {}
    if not keys:
        return out
    n = len(key_columns)
    if n == 1 and table.primary_key == tuple(key_columns):
        # Primary-key lookups compare in the column's own type so the index is used.
        col = key_columns[0]
        q = sql.SQL("SELECT {k}::text, {c} FROM {t} WHERE {k} = ANY(%s::{typ}[])").format(
            k=sql.Identifier(col), c=sql.SQL(", ").join(map(sql.Identifier, columns)), t=ident(table.name),
            typ=sql.SQL(table.columns[col].type))
        wanted = {k[0]: k for k in keys}
        items = list(wanted)
        for i in range(0, len(items), 5000):
            for row in conn.execute(q, [items[i : i + 5000]]).fetchall():
                if row[0] in wanted:
                    out[wanted[row[0]]] = tuple(row[1:])
        return out
    by_text = {tuple(str(v) for v in k): k for k in keys}
    q = sql.SQL(
        "SELECT {k}, {c} FROM {t} WHERE ({kt}) IN (SELECT * FROM unnest({arrays}))"
    ).format(
        k=sql.SQL(", ").join(sql.SQL("{c}::text").format(c=sql.Identifier(c)) for c in key_columns),
        c=sql.SQL(", ").join(map(sql.Identifier, columns)),
        t=ident(table.name),
        kt=sql.SQL(", ").join(sql.SQL("{c}::text").format(c=sql.Identifier(c)) for c in key_columns),
        arrays=sql.SQL(", ").join(sql.SQL("%s::text[]") for _ in key_columns),
    )
    items = list(by_text)
    for i in range(0, len(items), 5000):
        chunk = items[i : i + 5000]
        params = [[k[j] for k in chunk] for j in range(n)]
        for row in conn.execute(q, params).fetchall():
            text_key = tuple(row[:n])
            if text_key in by_text:
                out[by_text[text_key]] = tuple(row[n:])
    return out
