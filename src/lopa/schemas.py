"""Load the published schemas of real open-source apps into Postgres.

The benchmark uses them as an answer key: each app's declared foreign keys are
hidden from lopa, and lopa has to find them again from names alone. Files are
downloaded at a pinned commit into bench/cache (they are AGPL/GPL code, so they
are not copied into this repo) and their SHA-256 is recorded with the results.
"""

from __future__ import annotations

import hashlib
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import psycopg


@dataclass(frozen=True)
class Source:
    name: str
    repo: str
    sha: str
    path: str
    license: str
    split: str = "dev"  # dev: looked at while tuning the link rules; heldout: only run after tuning

    @property
    def url(self) -> str:
        return f"https://raw.githubusercontent.com/{self.repo}/{self.sha}/{self.path}"


SOURCES = [
    Source("mastodon", "mastodon/mastodon", "c89a650f2d2fd306b3ab5778fbd959a78a02530d", "db/schema.rb", "AGPL-3.0"),
    Source("chatwoot", "chatwoot/chatwoot", "829c3ab282079c11c92f4d2da75c750f42e3d855", "db/schema.rb", "MIT (ee/ excluded)"),
    Source("forem", "forem/forem", "c55600f2c57eef6760014ddc914abddb0bea4723", "db/schema.rb", "AGPL-3.0"),
    Source("lobsters", "lobsters/lobsters", "1f98e711ff34fa43a1388014c2a4b6d0aec0560d", "db/schema.rb", "BSD-3-Clause"),
    Source("loomio", "loomio/loomio", "3a3c2bb70baa89a79af7f7fdda4e36919affbcc2", "db/schema.rb", "AGPL-3.0"),
    Source("openfoodnetwork", "openfoodfoundation/openfoodnetwork", "36270ad56d6bfea871543a8016ee60d621736e02",
           "db/schema.rb", "AGPL-3.0"),
    Source("consul", "consuldemocracy/consuldemocracy", "8359a1754c63c58702f01704bb266f377e328e8a", "db/schema.rb",
           "AGPL-3.0"),
    Source("discourse", "discourse/discourse", "64ba4d20148d67e76f0164f70d61de892d797782", "db/structure.sql",
           "GPL-2.0"),
    Source("gitlab", "gitlabhq/gitlabhq", "d7b9a6176ab4e279465ba3ee09922cde2b74de47", "db/structure.sql", "MIT (ee/ excluded)"),
    # Held out: chosen and pinned before the second version of the link rules was run on them.
    Source("maybe", "maybe-finance/maybe", "77b5469832758d1cbee1a940f3012a1ae1c74cd3", "db/schema.rb", "AGPL-3.0", "heldout"),
    Source("fat_free_crm", "fatfreecrm/fat_free_crm", "8c844a1a326c0b78e9709319c0082c231cf1e122", "db/schema.rb",
           "MIT", "heldout"),
    Source("osem", "openSUSE/osem", "d3d0971be3954ee0dbbcd79404df884dec0f5970", "db/schema.rb", "MIT", "heldout"),
    Source("rubygems", "rubygems/rubygems.org", "957ce0e13c9fbea292cf812d1991808e54376b48", "db/schema.rb", "MIT", "heldout"),
    Source("openstreetmap", "openstreetmap/openstreetmap-website", "7996d5b3c18425274bfd8150932390f01823417c",
           "db/structure.sql", "GPL-2.0", "heldout"),
    Source("codetriage", "codetriage/codetriage", "b1041cb92c9dba6f7fc07f15d1bd1b6a8f429d80", "db/schema.rb", "MIT", "heldout"),
]


def fetch(src: Source, cache: Path) -> tuple[str, str]:
    """File text and its SHA-256, downloading once into `cache`."""
    path = cache / f"{src.name}-{src.sha[:12]}-{Path(src.path).name}"
    if not path.exists():
        cache.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(src.url, headers={"User-Agent": "lopa-bench"})
        with urllib.request.urlopen(req, timeout=120) as r:
            path.write_bytes(r.read())
    data = path.read_bytes()
    return data.decode("utf-8"), hashlib.sha256(data).hexdigest()


# ---------- Rails db/schema.rb -------------------------------------------------

_TYPES = {
    "string": "character varying", "text": "text", "integer": "integer", "bigint": "bigint",
    "boolean": "boolean", "datetime": "timestamp", "timestamp": "timestamp", "timestamptz": "timestamptz",
    "date": "date", "time": "time", "float": "double precision", "decimal": "numeric", "json": "json",
    "jsonb": "jsonb", "uuid": "uuid", "inet": "inet", "cidr": "cidr", "binary": "bytea", "citext": "text",
    "hstore": "text", "interval": "interval", "tsvector": "tsvector", "enum": "text", "ltree": "text",
    "daterange": "text", "tsrange": "text", "int4range": "text", "macaddr": "text", "oid": "bigint",
    "serial": "integer", "bigserial": "bigint", "xml": "text", "money": "numeric", "point": "text",
}
_CREATE = re.compile(r'^\s*create_table "(?P<name>[^"]+)"(?P<opts>[^\n]*?) do \|t\|\s*$')
_COLUMN = re.compile(r'^\s*t\.(?P<type>\w+)\s+"(?P<name>[^"]+)"(?P<opts>.*)$')
_FK = re.compile(r'^\s*add_foreign_key "(?P<from>[^"]+)", "(?P<to>[^"]+)"(?P<opts>.*)$')


def singularize(word: str) -> str:
    irregular = {"people": "person", "statuses": "status", "aliases": "alias", "addresses": "address",
                 "children": "child", "analyses": "analysis", "indices": "index", "media": "media"}
    if word in irregular:
        return irregular[word]
    for suffix, repl in (("ies", "y"), ("sses", "ss"), ("xes", "x"), ("ches", "ch"), ("shes", "sh"), ("uses", "us")):
        if word.endswith(suffix):
            return word[: -len(suffix)] + repl
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


def _opt(opts: str, key: str) -> str | None:
    m = re.search(rf'{key}:\s*(?:"([^"]+)"|:(\w+)|(\[[^\]]*\])|(\w+))', opts)
    if not m:
        return None
    return next(g for g in m.groups() if g is not None)


def rails_to_sql(text: str) -> tuple[list[str], dict]:
    """DDL for every table and foreign key in a Rails schema.rb, plus parse stats."""
    stmts: list[str] = []
    stats = {"tables": 0, "columns": 0, "foreign_keys": 0, "skipped_foreign_keys": 0}
    columns: dict[str, set[str]] = {}
    current: str | None = None
    cols: list[str] = []
    pk: list[str] = []
    for line in text.splitlines():
        if current is None:
            m = _CREATE.match(line)
            if not m:
                continue
            current, opts = m.group("name"), m.group("opts")
            id_kind = _opt(opts, "id")
            pkey = _opt(opts, "primary_key")
            cols, pk = [], []
            columns[current] = set()
            if pkey and pkey.startswith("["):
                pk = re.findall(r'"([^"]+)"', pkey)  # composite key: its columns are declared below
            elif id_kind != "false":
                name = pkey or "id"
                typ = {"uuid": "uuid", "serial": "integer", "integer": "integer", "string": "character varying"}.get(id_kind or "", "bigint")
                cols.append(f'"{name}" {typ} NOT NULL')
                columns[current].add(name)
                pk = [name]
            continue
        if line.strip() == "end":
            body = cols + ([f"PRIMARY KEY ({', '.join(chr(34) + c + chr(34) for c in pk)})"] if pk else [])
            stmts.append(f'CREATE TABLE "{current}" ({", ".join(body) or ""});')
            stats["tables"] += 1
            current = None
            continue
        m = _COLUMN.match(line)
        if not m or m.group("type") in ("index", "check_constraint", "virtual", "exclusion_constraint"):
            if line.strip().startswith("t.timestamps"):
                for c in ("created_at", "updated_at"):
                    cols.append(f'"{c}" timestamp NOT NULL')
                    columns[current].add(c)
            continue
        typ = _TYPES.get(m.group("type"), "text")
        opts = m.group("opts")
        if "array: true" in opts:
            typ += "[]"
        null = " NOT NULL" if "null: false" in opts else ""
        name = m.group("name")
        if name in columns[current]:
            continue
        cols.append(f'"{name}" {typ}{null}')
        columns[current].add(name)
        stats["columns"] += 1
    for line in text.splitlines():
        m = _FK.match(line)
        if not m:
            continue
        child, parent, opts = m.group("from"), m.group("to"), m.group("opts")
        col = _opt(opts, "column") or f"{singularize(parent)}_id"
        pcol = _opt(opts, "primary_key") or "id"
        if col not in columns.get(child, ()) or pcol not in columns.get(parent, ()):
            stats["skipped_foreign_keys"] += 1
            continue
        on_delete = {"cascade": " ON DELETE CASCADE", "nullify": " ON DELETE SET NULL",
                     "restrict": " ON DELETE RESTRICT"}.get(_opt(opts, "on_delete") or "", "")
        stmts.append(f'ALTER TABLE "{child}" ADD FOREIGN KEY ("{col}") REFERENCES "{parent}" ("{pcol}"){on_delete} NOT VALID;')
        stats["foreign_keys"] += 1
    return stmts, stats


# ---------- pg_dump structure.sql ----------------------------------------------

def split_sql(text: str) -> list[str]:
    """Split a pg_dump file into statements, respecting quotes and $tag$ bodies."""
    out, buf, i, n = [], [], 0, len(text)
    quote: str | None = None
    while i < n:
        ch = text[i]
        if quote:
            if text.startswith(quote, i):
                buf.append(quote)
                i += len(quote)
                quote = None
                continue
            buf.append(ch)
            i += 1
            continue
        if ch == "-" and text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if ch == "\\" and (i == 0 or text[i - 1] == "\n"):
            j = text.find("\n", i)  # psql meta-command such as \restrict
            i = n if j < 0 else j + 1
            continue
        if ch == "'":
            quote = "'"
        elif ch == "$":
            m = re.match(r"\$[A-Za-z_]*\$", text[i:])
            if m:
                quote = m.group(0)
                buf.append(quote)
                i += len(quote)
                continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out


_KEEP = re.compile(r"^(CREATE EXTENSION|CREATE TABLE|ALTER TABLE( ONLY)? \S+\s+ADD CONSTRAINT|CREATE SCHEMA|CREATE TYPE|CREATE SEQUENCE|"
                   r"ALTER TABLE( ONLY)? \S+ ATTACH PARTITION)", re.IGNORECASE)


def structure_statements(text: str) -> list[str]:
    """Only what defines tables and keys; functions, triggers and indexes are not needed."""
    return [s for s in split_sql(text) if _KEEP.match(s.lstrip())]


def load(conn: psycopg.Connection, statements: list[str]) -> dict:
    """Run statements one by one (autocommit), counting the ones Postgres rejects."""
    ok = failed = 0
    errors: dict[str, int] = {}
    for stmt in statements:
        try:
            conn.execute(stmt)
            ok += 1
        except psycopg.Error as e:
            failed += 1
            key = (e.diag.message_primary or str(e)).split('"')[0][:60]
            errors[key] = errors.get(key, 0) + 1
    return {"ok": ok, "failed": failed, "errors": dict(sorted(errors.items(), key=lambda x: -x[1])[:8])}
