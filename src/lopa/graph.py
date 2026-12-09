"""The link graph: which rows point at which other rows.

Declared foreign keys are only part of the story. Rails and Django apps often
skip the constraint (`posts.author_id` with no FOREIGN KEY), and Rails
"polymorphic" pairs (`notifiable_type` + `notifiable_id`) can never be declared
at all. An erasure that only follows declared keys misses those rows, so links
are also inferred from names and checked against the data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import psycopg
from psycopg import sql

from .db import Catalog, ForeignKey, Table, ident

# Columns that point at a person even though no table is named after them.
PERSON_ALIASES = {
    "author", "owner", "creator", "created_by", "updated_by", "deleted_by", "user", "account",
    "sender", "recipient", "receiver", "assignee", "reporter", "buyer", "seller", "customer",
    "member", "reviewer", "approver", "inviter", "invited_by", "referrer", "referred_by",
    "actor", "agent", "requester", "uploader", "followed", "follower", "target_account",
    "from_account", "to_account", "blocked_user", "muted_user", "editor", "moderator",
}

SELF_REFERENCES = {"parent", "reply_to", "in_reply_to", "replied_to", "original", "previous"}

_ID_SUFFIX = re.compile(r"^(?P<stem>.+?)(_id|_uuid|Id|ID|Uuid)$")
_INTEGERISH = ("integer", "bigint", "smallint", "uuid", "numeric", "character varying", "text")


@dataclass
class Link:
    child: str
    columns: tuple[str, ...]
    parent: str
    parent_columns: tuple[str, ...]
    source: str  # declared | name | polymorphic
    confidence: float
    on_delete: str = ""  # only known for declared keys
    type_column: str = ""  # polymorphic: column holding the class name
    type_values: tuple[str, ...] = ()  # polymorphic: class names that mean this parent
    containment: float | None = None  # share of sampled child values found in parent
    evidence: str = ""

    @property
    def key(self) -> tuple:
        return (self.child, self.columns, self.parent)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class Graph:
    links: list[Link]
    principal: str | None = None
    warnings: list[str] = field(default_factory=list)

    def outgoing(self, table: str) -> list[Link]:
        return [l for l in self.links if l.child == table]

    def incoming(self, table: str) -> list[Link]:
        return [l for l in self.links if l.parent == table]


def _plural_forms(stem: str) -> list[str]:
    forms = [stem, stem + "s", stem + "es"]
    if stem.endswith("y"):
        forms.append(stem[:-1] + "ies")
    if stem.endswith("s"):
        forms.append(stem[:-1])
    irregular = {"person": "people", "child": "children", "status": "statuses", "address": "addresses"}
    if stem in irregular:
        forms.append(irregular[stem])
    return forms


def rails_class_to_table(class_name: str) -> list[str]:
    """`Status` -> statuses, `Admin::ActionLog` -> admin_action_logs (and action_logs)."""
    parts = [re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", p).lower() for p in class_name.split("::")]
    candidates = []
    for joined in ("_".join(parts), parts[-1]):
        candidates.extend(_plural_forms(joined))
    return candidates


def _find_table(catalog: Catalog, names: list[str], schema: str) -> Table | None:
    for n in names:
        for qualified in (f"{schema}.{n}", f"public.{n}"):
            if qualified in catalog.tables:
                return catalog.tables[qualified]
    return None


def _single_key(table: Table) -> str | None:
    if len(table.primary_key) == 1:
        return table.primary_key[0]
    if "id" in table.columns:
        return "id"
    return None


def declared_links(catalog: Catalog) -> list[Link]:
    return [
        Link(fk.table, fk.columns, fk.ref_table, fk.ref_columns, "declared", 1.0, on_delete=fk.on_delete,
             evidence=f"FOREIGN KEY {fk.name}")
        for fk in catalog.foreign_keys
    ]


def _target_for(catalog: Catalog, table: Table, stem: str, principal: str | None) -> tuple[Table | None, str]:
    """The table a `<stem>_id` column most likely points at, and how it was chosen.

    Tried in order: a table named after the stem or its tail (`in_reply_to_account`
    -> accounts); the same name with the child's prefix (`spree_orders.user_id` ->
    spree_users, Rails engines do this); a self reference; a person.
    """
    schema = table.name.split(".", 1)[0]
    tokens = stem.split("_")
    for i in range(len(tokens)):
        found = _find_table(catalog, _plural_forms("_".join(tokens[i:])), schema)
        if found:
            return found, "table name"
    child_tokens = table.short.split(".")[-1].split("_")
    forms = _plural_forms(stem) + _plural_forms(tokens[-1])
    for i in range(min(3, len(child_tokens) - 1), 0, -1):
        prefix = "_".join(child_tokens[:i])
        found = _find_table(catalog, [f"{prefix}_{f}" for f in forms], schema)
        if found and found.name != table.name:
            return found, f"table name with prefix {prefix}_"
    if stem in SELF_REFERENCES:
        return table, "self reference"
    if principal and (stem in PERSON_ALIASES or tokens[-1] in PERSON_ALIASES or stem.endswith("_by")
                      or (len(tokens[-1]) > 4 and tokens[-1].endswith(("er", "or")))):
        return catalog.tables[principal], "person alias"
    return None, ""


def name_links(catalog: Catalog, principal: str | None, skip: set[tuple[str, tuple[str, ...]]]) -> list[Link]:
    """Links guessed from column names: `<thing>_id` -> table `things`."""
    links: list[Link] = []
    for table in catalog.tables.values():
        schema = table.name.split(".", 1)[0]
        cols = table.columns
        for col in cols.values():
            if (table.name, (col.name,)) in skip or col.name == "id":
                continue
            m = _ID_SUFFIX.match(col.name)
            if not m or not col.type.startswith(_INTEGERISH):
                continue
            stem = m.group("stem").lower().rstrip("_")
            if not stem:
                continue
            type_col = f"{stem}_type"
            if type_col in cols:
                continue  # polymorphic pair, handled separately
            target, via = _target_for(catalog, table, stem, principal)
            if target is None:
                continue
            key = _single_key(target)
            if key is None:
                continue
            links.append(Link(table.name, (col.name,), target.name, (key,), "name", 0.6,
                              evidence=f"{col.name} -> {target.short} ({via})"))
    return links


def polymorphic_links(conn: psycopg.Connection | None, catalog: Catalog) -> tuple[list[Link], list[str]]:
    """Rails `x_type` + `x_id` pairs, one link per class name found in the data."""
    links: list[Link] = []
    warnings: list[str] = []
    for table in catalog.tables.values():
        for col in table.columns.values():
            if not col.name.endswith("_type") or not col.is_text:
                continue
            stem = col.name[: -len("_type")]
            id_col = f"{stem}_id"
            if id_col not in table.columns:
                continue
            class_names: list[str] = []
            if conn is not None:
                rows = conn.execute(
                    sql.SQL("SELECT DISTINCT {c} FROM {t} WHERE {c} IS NOT NULL LIMIT 50").format(
                        c=sql.Identifier(col.name), t=ident(table.name)
                    )
                ).fetchall()
                class_names = [r[0] for r in rows]
            if not class_names:
                warnings.append(f"{table.short}.{stem}: polymorphic pair with no data, targets unknown")
                continue
            for cls in class_names:
                target = _find_table(catalog, rails_class_to_table(cls), table.name.split(".", 1)[0])
                if target is None or _single_key(target) is None:
                    warnings.append(f"{table.short}.{stem}: type {cls!r} matches no table")
                    continue
                links.append(Link(table.name, (id_col,), target.name, (_single_key(target),), "polymorphic", 0.8,
                                  type_column=col.name, type_values=(cls,),
                                  evidence=f"{col.name} = {cls!r} -> {target.short}"))
    return links, warnings


def check_containment(conn: psycopg.Connection, catalog: Catalog, link: Link, sample: int = 500) -> float | None:
    """Share of distinct child values that exist in the parent key (None if the child is empty)."""
    child, parent = catalog.tables[link.child], catalog.tables[link.parent]
    c, p = link.columns[0], link.parent_columns[0]
    where = sql.SQL("{c} IS NOT NULL").format(c=sql.Identifier(c))
    params: list = []
    if link.type_column:
        where = sql.SQL("{w} AND {tc} = ANY(%s)").format(w=where, tc=sql.Identifier(link.type_column))
        params.append(list(link.type_values))
    q = sql.SQL(
        """
        WITH v AS (SELECT DISTINCT {c}::text AS v FROM {child} WHERE {where} LIMIT {n})
        SELECT count(*), count(*) FILTER (WHERE EXISTS (SELECT 1 FROM {parent} WHERE {p}::text = v.v)) FROM v
        """
    ).format(c=sql.Identifier(c), child=ident(child.name), where=where, n=sql.Literal(sample),
             parent=ident(parent.name), p=sql.Identifier(p))
    total, found = conn.execute(q, params).fetchone()
    return None if total == 0 else found / total


def guess_principal(catalog: Catalog, contact_tables: set[str]) -> str | None:
    """The table that represents a person: person-like name, contact columns, most references."""
    best, best_score = None, -1.0
    refs: dict[str, int] = {}
    for fk in catalog.foreign_keys:
        refs[fk.ref_table] = refs.get(fk.ref_table, 0) + 1
    for name, table in catalog.tables.items():
        short = table.short.split(".")[-1].lower()
        score = 0.0
        if short in ("users", "user", "accounts", "customers", "members", "people", "persons"):
            score += 3
        if name in contact_tables:
            score += 3
        if any(c in table.columns for c in ("encrypted_password", "password_digest", "password_hash", "crypted_password")):
            score += 2  # the table people log in with
        score += min(refs.get(name, 0), 20) / 10
        if score > best_score:
            best, best_score = name, score
    return best if best_score >= 3 else None


PERSON_PARENTS = {"accounts", "profiles", "people", "persons", "members", "customers", "user_profiles"}


def co_principals(g: "Graph", catalog: Catalog, principal: str) -> list[Link]:
    """Links from the person table to another table that is the same person.

    Mastodon keeps the login in `users` and the public identity in `accounts`
    (users.account_id -> accounts). Everything people post points at accounts,
    so the account row has to count as the person too."""
    return [l for l in g.outgoing(principal)
            if catalog.tables[l.parent].short.split(".")[-1] in PERSON_PARENTS and l.parent != principal]


def build(
    conn: psycopg.Connection | None,
    catalog: Catalog,
    principal: str | None = None,
    contact_tables: set[str] | None = None,
    use_declared: bool = True,
    verify: bool = True,
    extra: list[Link] | None = None,
) -> Graph:
    """Declared + inferred links. With `use_declared=False` the declared keys are
    hidden, which is how the benchmark measures inference on its own."""
    principal = principal or guess_principal(catalog, contact_tables or set())
    links = declared_links(catalog) if use_declared else []
    taken = {(l.child, l.columns) for l in links}
    inferred = name_links(catalog, principal, taken)
    poly, warnings = polymorphic_links(conn, catalog)
    taken |= {(l.child, l.columns) for l in poly}
    inferred = [l for l in inferred if (l.child, l.columns) not in taken] + poly
    if conn is not None and verify:
        kept = []
        for link in inferred:
            share = check_containment(conn, catalog, link)
            link.containment = share
            if share is None:
                link.evidence += "; child empty, not checked against data"
                kept.append(link)
            elif share >= 0.95:
                link.confidence = 0.9 if link.source == "name" else 0.95
                kept.append(link)
            elif share >= 0.5:
                link.confidence = 0.5
                link.evidence += f"; only {share:.0%} of values found in parent"
                kept.append(link)
            # below half: the name guessed wrong, drop it
        inferred = kept
    links.extend(inferred)
    links.extend(extra or [])
    for link in links:
        child = catalog.tables[link.child]
        if link.columns[0] not in child.indexed_leading and child.est_rows > 10_000:
            warnings.append(f"{child.short}.{link.columns[0]} has no index; erasure lookups will scan the table")
    return Graph(links=links, principal=principal, warnings=warnings)
