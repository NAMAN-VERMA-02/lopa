"""Run a reviewed plan as one atomic, verified transaction.

Order of events inside a single SERIALIZABLE transaction:
  1. Re-resolve the subject with the scan stored in the plan and rebuild the
     plan. If its hash differs from the reviewed plan, stop: the data changed
     (or a retention period ran out) since the review.
  2. Scrub, redact, then delete, checking every statement touched exactly the
     rows the plan named.
  3. Search the whole database again for the subject's identifiers. Any copy
     outside a row the law says to keep fails the run and rolls everything back.
  4. Commit, then append a receipt to the hash-chained ledger.
A concurrent write to the same rows makes Postgres abort the transaction
instead of letting the erasure race it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from . import ledger as ledger_mod
from . import plan as plan_mod
from .db import Catalog, ident, load_catalog
from .detect import Finding
from .graph import Graph, Link
from .policy import Decision, Profile, Rules, decide
from .resolve import Resolution, Subject, _mentions, resolve

REDACTED = "[redacted]"


class PlanMismatch(RuntimeError):
    pass


class VerificationFailed(RuntimeError):
    def __init__(self, residue: dict):
        self.residue = residue
        lines = [f"{t}{list(k)}: {', '.join(sorted(c))}" for (t, k), c in sorted(residue.items())][:10]
        super().__init__("identifiers still present after erasure:\n  " + "\n  ".join(lines))


@dataclass
class Context:
    rules: Rules
    profile: Profile = field(default_factory=Profile)
    tables: dict = field(default_factory=dict)
    principal: str | None = None
    key: bytes = b""
    today: date | None = None
    deep: bool = True


def from_snapshot(snap: dict) -> tuple[list[Finding], Graph]:
    findings = [Finding(**{**f, "example": ""}) for f in snap["findings"]]
    links = []
    for l in snap["links"]:
        l = dict(l)
        for k in ("columns", "parent_columns", "type_values"):
            l[k] = tuple(l.get(k) or ())
        links.append(Link(**l))
    return findings, Graph(links=links, principal=snap.get("principal"))


def make_plan(conn, catalog: Catalog, findings: list[Finding], graph: Graph, subject: Subject,
              ctx: Context) -> tuple[plan_mod.Plan, Resolution]:
    res = resolve(conn, catalog, graph, findings, subject, principal=ctx.principal, deep=ctx.deep)
    decisions = decide(conn, catalog, findings, res, ctx.rules, ctx.profile, ctx.tables, ctx.today)
    p = plan_mod.build(conn, catalog, graph, findings, res, decisions, ctx.key, ctx.rules.meta)
    return p, res


# ---------- redaction ---------------------------------------------------------

def _patterns(identifiers: dict[str, set[str]]) -> list[re.Pattern]:
    pats = []
    for kind, values in identifiers.items():
        for v in values:
            if kind == "in_mobile":
                digits = r"[\s\-]?".join(v)
                pats.append(re.compile(rf"(?<!\d)(?:\+?91[\s\-]?|0)?{digits}(?!\d)"))
            elif kind == "aadhaar":
                pats.append(re.compile(rf"(?<!\d){v[:4]}[\s\-]?{v[4:8]}[\s\-]?{v[8:]}(?!\d)"))
            else:
                pats.append(re.compile(re.escape(v), re.IGNORECASE))
    return pats


def redact_text(text: str, patterns: list[re.Pattern]) -> str:
    for p in patterns:
        text = p.sub(REDACTED, text)
    return text


def redact_value(value, patterns: list[re.Pattern]):
    """Redact inside strings, lists and dicts; numbers that are an identifier become text."""
    if isinstance(value, str):
        return redact_text(value, patterns)
    if isinstance(value, dict):
        return {k: redact_value(v, patterns) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(v, patterns) for v in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        s = str(value)
        return REDACTED if redact_text(s, patterns) != s else value
    return value


# ---------- verification ------------------------------------------------------

def residue(conn, catalog: Catalog, findings: list[Finding], identifiers: dict[str, set[str]],
            allowed: dict[tuple[str, tuple], set[str]] | None = None, deep: bool = True) -> dict:
    """Rows still holding any of the identifiers, minus what the plan keeps on purpose."""
    probe = Resolution(Subject(), "", {}, {}, {}, identifiers={k: set(v) for k, v in identifiers.items()})
    _mentions(conn, catalog, findings, probe, deep)
    out = {}
    for table, rows in probe.rows.items():
        for key, ref in rows.items():
            cols = set(ref.columns) - (allowed or {}).get((table, key), set())
            if cols:
                out[(table, key)] = cols
    return out


def explain_residue(conn, catalog: Catalog, findings: list[Finding], left: dict, ctx: Context) -> list[dict]:
    """For each row still holding an identifier, say whether the law keeps it.

    After an erasure the person's own rows can no longer be traced back to them
    (the account is a tombstone), so each row is judged on its table's record
    class and date alone, as if it were the person's own row."""
    from .policy import _decide_row, classify_table, pick_date_column
    from .resolve import RowRef
    from .db import fetch_by_keys

    today = ctx.today or datetime.now(timezone.utc).date()
    pii: dict[str, dict[str, str]] = {}
    for f in findings:
        if f.confidence >= 0.6:
            pii.setdefault(f.table, {})[f.column] = f.category
    out = []
    by_table: dict[str, list] = {}
    for (table, key), cols in left.items():
        by_table.setdefault(table, []).append((key, cols))
    for table, items in sorted(by_table.items()):
        t = catalog.tables[table]
        kc = list(t.primary_key or t.columns)
        cls = classify_table(t.short, ctx.rules, ctx.tables)
        date_col = pick_date_column(catalog, table, ctx.tables)
        dates = fetch_by_keys(conn, t, kc, [k for k, _ in items], [date_col]) if date_col else {}
        for key, cols in items:
            v = dates.get(key, (None,))[0]
            when = v.date() if isinstance(v, datetime) else v
            d = _decide_row(RowRef(table, key, tuple(kc), "exclusive", "residue"), cls, when,
                            pii.get(table, {}), ctx.rules, ctx.profile, today)
            kept = d.action == "retain" and not (set(cols) & set(d.scrub_columns))
            out.append({"table": table, "key": list(key), "columns": sorted(cols), "kept_by_law": kept,
                        "until": d.retain_until, "reason": d.reasons[0] if d.reasons else "", "action": d.action})
    return out


def allowed_residue(decisions: list[Decision], catalog: Catalog) -> dict[tuple[str, tuple], set[str]]:
    """Columns that may still hold identifiers after the run: kept rows (minus their
    scrubbed columns) and rows waiting for human review."""
    out: dict[tuple[str, tuple], set[str]] = {}
    for d in decisions:
        if d.action in ("retain", "review"):
            cols = set(catalog.tables[d.table].columns) - set(d.scrub_columns)
            out[(d.table, tuple(d.key))] = cols
    return out


# ---------- execution ---------------------------------------------------------

def _key_match(table, key_columns: list[str]) -> sql.Composable:
    if len(key_columns) == 1 and table.primary_key == tuple(key_columns):
        # Typed comparison so the primary-key index is used.
        c = key_columns[0]
        return sql.SQL("{c} = ANY(%s::{t}[])").format(c=sql.Identifier(c), t=sql.SQL(table.columns[c].type))
    kt = sql.SQL(", ").join(sql.SQL("{c}::text").format(c=sql.Identifier(c)) for c in key_columns)
    arrays = sql.SQL(", ").join(sql.SQL("%s::text[]") for _ in key_columns)
    return sql.SQL("({kt}) IN (SELECT * FROM unnest({a}))").format(kt=kt, a=arrays)


def _key_params(keys: list[list[str]], n: int) -> list[list[str]]:
    return [[k[i] for k in keys] for i in range(n)]


def _row_key_expr(key_columns: list[str]) -> sql.Composable:
    return sql.SQL("concat_ws('|', {cols})").format(
        cols=sql.SQL(", ").join(sql.SQL("{c}::text").format(c=sql.Identifier(c)) for c in key_columns))


def _run(conn, catalog: Catalog, op: dict, patterns: list[re.Pattern]) -> int:
    table = catalog.tables[op["table"]]
    kc, keys = op["key_columns"], op["keys"]
    where = _key_match(table, kc)
    params = _key_params(keys, len(kc))
    if op["op"] == "delete":
        cur = conn.execute(sql.SQL("DELETE FROM {t} WHERE {w}").format(t=ident(table.name), w=where), params)
        return cur.rowcount
    if op["op"] == "scrub":
        sets = sql.SQL(", ").join(
            sql.SQL("{c} = {v}").format(c=sql.Identifier(c), v=plan_mod.placeholder(table, c, _row_key_expr(kc)))
            for c in op["columns"])
        cur = conn.execute(sql.SQL("UPDATE {t} SET {s} WHERE {w}").format(t=ident(table.name), s=sets, w=where), params)
        return cur.rowcount
    # redact: rewrite the text in Python so JSON stays valid
    cols = op["columns"]
    sel = sql.SQL("SELECT {k}, {c} FROM {t} WHERE {w} FOR UPDATE").format(
        k=sql.SQL(", ").join(sql.SQL("{c}::text AS {a}").format(c=sql.Identifier(c), a=sql.Identifier(f"__k{i}"))
                             for i, c in enumerate(kc)),
        c=sql.SQL(", ").join(map(sql.Identifier, cols)), t=ident(table.name), w=where)
    touched = 0
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(sel, params).fetchall()
    for row in rows:
        key = [row[f"__k{i}"] for i in range(len(kc))]
        new = {}
        for c in cols:
            v = row[c]
            col = table.columns[c]
            if v is None:
                continue
            if col.is_json:
                nv = redact_value(v, patterns)
                if nv != v:
                    new[c] = psycopg.types.json.Jsonb(nv) if col.type == "jsonb" else psycopg.types.json.Json(nv)
            else:
                text = str(v)
                nt = redact_text(text, patterns)
                if nt != text:
                    # A column that is nothing but the identifier is cleared, not left as "[redacted]".
                    new[c] = plan_mod.placeholder(table, c, _row_key_expr(kc)) if nt.strip() == REDACTED else nt
        if not new:
            continue
        sets = sql.SQL(", ").join(
            sql.SQL("{c} = {v}").format(c=sql.Identifier(c), v=v if isinstance(v, sql.Composable) else sql.Placeholder())
            for c, v in new.items())
        values = [v for v in new.values() if not isinstance(v, sql.Composable)]
        conn.execute(sql.SQL("UPDATE {t} SET {s} WHERE {w}").format(t=ident(table.name), s=sets, w=where),
                     values + _key_params([key], len(kc)))
        touched += 1
    return len(rows) if rows else touched


def apply(dsn: str, reviewed: dict, subject: Subject, ctx: Context, ledger_path: str | None = None,
          force: bool = False) -> dict:
    """Execute a reviewed plan. Returns the receipt (also appended to the ledger)."""
    findings, graph = from_snapshot(reviewed["snapshot"])
    conn = psycopg.connect(dsn, autocommit=False)
    conn.isolation_level = psycopg.IsolationLevel.SERIALIZABLE
    started = datetime.now(timezone.utc)
    try:
        conn.execute("SET LOCAL lock_timeout = '5s'")
        conn.execute("SET LOCAL statement_timeout = '120s'")
        catalog = load_catalog(conn)
        fresh, res = make_plan(conn, catalog, findings, graph, subject, ctx)
        if fresh.hash != reviewed["hash"]:
            raise PlanMismatch(
                "the plan no longer matches the database (rows or dates changed since review); run `lopa plan` again")
        patterns = _patterns(res.identifiers)
        counts: dict[str, int] = {}
        for op in fresh.to_dict()["operations"]:
            n = _run(conn, catalog, op, patterns)
            if op["op"] in ("delete", "scrub") and n != len(op["keys"]):
                raise RuntimeError(f"{op['op']} on {op['table']} touched {n} rows, plan said {len(op['keys'])}")
            counts[op["op"]] = counts.get(op["op"], 0) + n
        left = residue(conn, catalog, findings, res.identifiers, allowed_residue(fresh.decisions, catalog), ctx.deep)
        if left and not force:
            raise VerificationFailed(left)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    summary = fresh.summary()
    kept = [d for d in fresh.decisions if d.action == "retain"]
    receipt = {
        "type": "erasure",
        "plan_id": reviewed["id"],
        "plan_hash": fresh.hash,
        "subject_hmac": fresh.subject_hmac,
        "database": fresh.database,
        "started_at": started.isoformat(timespec="seconds"),
        "rows": counts,
        "decisions": summary["decisions"],
        "retained_until": max((d.retain_until for d in kept if d.retain_until), default=None),
        "next_review": min((d.next_review for d in kept if d.next_review), default=None),
        "obligations": sorted({r for d in fresh.decisions for r in d.reasons}),
        "residue_outside_kept_rows": sum(len(c) for c in left.values()),
        "forced": bool(left and force),
        "rules": ctx.rules.meta,
    }
    if ledger_path:
        receipt = ledger_mod.append(ledger_path, receipt)
    return json.loads(json.dumps(receipt, default=str))
