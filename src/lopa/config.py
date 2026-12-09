"""lopa.yaml: what the database cannot tell lopa by itself.

Everything is optional. A minimal file names the principal table and the
record class of tables lopa cannot guess:

    principal: users
    fiduciary:
      entity: company          # company | llp | individual | other
      gst_registered: true
      regulators: [rbi]        # rbi, pmla, sebi, irdai ... decide which rules apply
      rule_8_3_scope: narrow   # narrow | broad (see rules/india.yaml)
    tables:
      invoices: {class: tax_invoice, date_column: issued_at}
      schema_migrations: {ignore: true}
    links:                     # references the database does not declare
      - {child: legacy_orders, column: cust_ref, parent: users}
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import psycopg
import yaml

from . import detect, graph
from .db import Catalog, load_catalog
from .graph import Graph, Link
from .policy import Profile, Rules

DEFAULT_FILE = "lopa.yaml"


@dataclass
class Config:
    principal: str | None = None
    profile: Profile = field(default_factory=Profile)
    tables: dict[str, dict] = field(default_factory=dict)
    links: list[dict] = field(default_factory=list)
    rules_path: str | None = None
    sample: int = 200
    schemas: list[str] | None = None
    ledger: str = "lopa-ledger.jsonl"

    @classmethod
    def load(cls, path: str | None) -> "Config":
        if path is None:
            if not Path(DEFAULT_FILE).exists():
                return cls()
            path = DEFAULT_FILE
        doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        unknown = set(doc) - {"principal", "fiduciary", "tables", "links", "rules", "sample", "schemas", "ledger"}
        if unknown:
            raise ValueError(f"{path}: unknown keys {sorted(unknown)}")
        fid = doc.get("fiduciary") or {}
        profile = Profile(
            entity=fid.get("entity", "company"),
            gst_registered=bool(fid.get("gst_registered", True)),
            regulators=list(fid.get("regulators") or []),
            rule_8_3_scope=fid.get("rule_8_3_scope", "narrow"),
        )
        if profile.rule_8_3_scope not in ("narrow", "broad"):
            raise ValueError(f"{path}: rule_8_3_scope must be narrow or broad")
        return cls(
            principal=doc.get("principal"),
            profile=profile,
            tables=doc.get("tables") or {},
            links=doc.get("links") or [],
            rules_path=doc.get("rules"),
            sample=int(doc.get("sample", 200)),
            schemas=doc.get("schemas"),
            ledger=doc.get("ledger", "lopa-ledger.jsonl"),
        )

    def rules(self) -> Rules:
        return Rules.load(self.rules_path)

    def ignored(self) -> set[str]:
        return {name for name, spec in self.tables.items() if (spec or {}).get("ignore")}


@dataclass
class Analysis:
    catalog: Catalog
    findings: list[detect.Finding]
    graph: Graph


def _extra_links(cfg: Config, catalog: Catalog) -> list[Link]:
    out = []
    for spec in cfg.links:
        child = catalog.table(spec["child"])
        parent = catalog.table(spec["parent"])
        pcol = spec.get("parent_column") or (parent.primary_key[0] if parent.primary_key else "id")
        if spec["column"] not in child.columns or pcol not in parent.columns:
            raise ValueError(f"lopa.yaml link {spec}: column not found")
        out.append(Link(child.name, (spec["column"],), parent.name, (pcol,), "config", 1.0,
                        evidence="declared in lopa.yaml"))
    return out


def analyze(conn: psycopg.Connection, cfg: Config, sample: int | None = None) -> Analysis:
    """Catalog + personal-data scan + link graph, the input to everything else."""
    catalog = load_catalog(conn, cfg.schemas)
    for name in cfg.ignored():
        for qualified in (name, f"public.{name}"):
            catalog.tables.pop(qualified, None)
    catalog.foreign_keys = [fk for fk in catalog.foreign_keys
                            if fk.table in catalog.tables and fk.ref_table in catalog.tables]
    findings = detect.scan(conn, catalog, sample if sample is not None else cfg.sample)
    contact = {f.table for f in findings if f.category == "contact" and f.confidence >= 0.9}
    principal = catalog.table(cfg.principal).name if cfg.principal else None
    g = graph.build(conn, catalog, principal=principal, contact_tables=contact, extra=_extra_links(cfg, catalog))
    return Analysis(catalog, findings, g)
