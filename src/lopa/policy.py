"""Turn a resolution into a decision per row, citing the rule behind each one.

The policy is deliberately boring: for every row, collect the retention
obligations that apply to its record class, compute each one's end date, and
keep the row (restricted) until the latest of them. While a row is kept, only
the categories of data that the governing laws need are kept; the rest of the
person's data on that row is scrubbed. With no live obligation, the row is
erased. Anything lopa cannot classify goes to a human for review.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from importlib import resources
from pathlib import Path

import yaml

from .db import Catalog
from .detect import Finding
from .resolve import RowRef, Resolution

ACTIONS = ("delete", "scrub", "redact", "retain", "keep_for_other", "review")

DATE_COLUMNS = (
    "issued_at", "invoice_date", "placed_at", "paid_at", "transaction_date", "sent_at", "occurred_at",
    "created_at", "inserted_at", "created", "date", "updated_at",
)


@dataclass
class Profile:
    """Facts about the data fiduciary that decide which laws apply."""

    entity: str = "company"
    gst_registered: bool = True
    regulators: list[str] = field(default_factory=list)
    rule_8_3_scope: str = "narrow"

    def matches(self, when: dict | None) -> bool:
        for key, want in (when or {}).items():
            if key == "regulator":
                if want not in self.regulators:
                    return False
            elif getattr(self, key, None) != want:
                return False
        return True


@dataclass
class Obligation:
    id: str
    law: str
    provision: str
    summary: str
    effect: str
    applies_to: set[str] | str
    source: str
    verified: bool
    period: str = ""
    start: str = ""
    keep: set[str] | str = "all"
    when: dict = field(default_factory=dict)
    applies_to_broad: set[str] | str | None = None
    note: str = ""

    def classes(self, profile: Profile) -> set[str] | str:
        if self.id == "dpdp-rule-8-3" and profile.rule_8_3_scope == "broad" and self.applies_to_broad:
            return self.applies_to_broad
        return self.applies_to

    def cite(self) -> str:
        return f"{self.law}, {self.provision}"


@dataclass
class Rules:
    obligations: list[Obligation]
    classes: dict[str, dict]
    defaults: dict
    meta: dict

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Rules":
        if path is None:
            text = resources.files("lopa").joinpath("rules/india.yaml").read_text(encoding="utf-8")
        else:
            text = Path(path).read_text(encoding="utf-8")
        doc = yaml.safe_load(text)
        obligations = []
        for o in doc["obligations"]:
            def as_set(v):
                return v if v in (None, "all") else set(v)
            obligations.append(Obligation(
                id=o["id"], law=o["law"], provision=o["provision"], summary=" ".join(o["summary"].split()),
                effect=o["effect"], applies_to=as_set(o["applies_to"]), source=o["source"],
                verified=bool(o.get("verified")), period=o.get("period", ""), start=o.get("from", ""),
                keep=as_set(o.get("keep", "all")), when=o.get("when") or {},
                applies_to_broad=as_set(o.get("applies_to_broad")), note=o.get("note", ""),
            ))
        meta = {k: doc.get(k) for k in ("version", "jurisdiction", "retrieved", "reviewed_by")}
        return cls(obligations, doc["record_classes"], doc.get("defaults", {}), meta)

    def by_id(self, oid: str) -> Obligation:
        return next(o for o in self.obligations if o.id == oid)


@dataclass
class Decision:
    table: str
    key: tuple
    key_columns: tuple[str, ...]
    status: str
    record_class: str | None
    action: str
    scrub_columns: list[str] = field(default_factory=list)
    redact_columns: list[str] = field(default_factory=list)
    retain_until: date | None = None
    reasons: list[str] = field(default_factory=list)  # obligation ids
    note: str = ""
    row_date: date | None = None
    # When the kept data shrinks next (an obligation ends and the rest need fewer
    # fields), and the scrub that is due then. Re-run lopa on that date.
    next_review: date | None = None
    next_scrub: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "table": self.table, "key": [str(k) for k in self.key], "key_columns": list(self.key_columns),
            "status": self.status, "record_class": self.record_class, "action": self.action,
            "scrub_columns": self.scrub_columns, "redact_columns": self.redact_columns,
            "retain_until": self.retain_until.isoformat() if self.retain_until else None,
            "reasons": self.reasons, "note": self.note,
            "row_date": self.row_date.isoformat() if self.row_date else None,
            "next_review": self.next_review.isoformat() if self.next_review else None,
            "next_scrub": self.next_scrub,
        }


_PERIOD = re.compile(r"^P(?:(\d+)Y)?(?:(\d+)M)?(?:(\d+)D)?$")


def add_period(start: date, period: str) -> date:
    m = _PERIOD.match(period)
    if not m or not any(m.groups()):
        raise ValueError(f"bad period {period!r}")
    years, months, days = (int(x or 0) for x in m.groups())
    total = start.month - 1 + months
    y, mo = start.year + years + total // 12, total % 12 + 1
    d = min(start.day, calendar.monthrange(y, mo)[1])
    return date(y, mo, d) + timedelta(days=days)


def fy_end(d: date) -> date:
    """Indian financial year ends on 31 March."""
    return date(d.year if d.month <= 3 else d.year + 1, 3, 31)


def gst_annual_return_due(d: date) -> date:
    """GSTR-9 for a financial year is due on 31 December after it ends."""
    return date(fy_end(d).year, 12, 31)


def start_date(event: str, row_date: date | None, request: date) -> date | None:
    if event == "relationship_end":
        return request
    if row_date is None:
        return None
    return {"row_date": row_date, "fy_end": fy_end(row_date), "gst_annual_return_due": gst_annual_return_due(row_date)}.get(event)


def classify_table(short_name: str, rules: Rules, overrides: dict[str, dict]) -> str | None:
    name = short_name.split(".")[-1]
    conf = overrides.get(name) or overrides.get(short_name) or {}
    if conf.get("class"):
        return conf["class"]
    for cls, spec in rules.classes.items():
        if name.lower() in spec.get("name_hints", []):
            return cls
    return None


def pick_date_column(catalog: Catalog, table: str, overrides: dict[str, dict]) -> str | None:
    t = catalog.tables[table]
    conf = overrides.get(t.short) or {}
    if conf.get("date_column"):
        return conf["date_column"]
    for name in DATE_COLUMNS:
        col = t.columns.get(name)
        if col and (col.type == "date" or col.type.startswith("timestamp")):
            return name
    return None


def decide(
    conn,
    catalog: Catalog,
    findings: list[Finding],
    res: Resolution,
    rules: Rules,
    profile: Profile | None = None,
    tables: dict[str, dict] | None = None,
    today: date | None = None,
) -> list[Decision]:
    from .db import fetch_by_keys

    profile = profile or Profile()
    tables = tables or {}
    today = today or datetime.now(timezone.utc).date()
    pii: dict[str, dict[str, str]] = {}
    for f in findings:
        if f.confidence >= 0.6:
            pii.setdefault(f.table, {})[f.column] = f.category

    decisions: list[Decision] = []
    row_dates: dict[tuple[str, tuple], date | None] = {}
    order = sorted(res.rows, key=lambda t: res.distance.get(t, 99))
    for table_name in order:
        rows = res.rows[table_name]
        table = catalog.tables[table_name]
        cls = classify_table(table.short, rules, tables)
        date_col = pick_date_column(catalog, table_name, tables)
        if date_col:
            fetched = fetch_by_keys(conn, table, list(rows[next(iter(rows))].key_columns), list(rows), [date_col])
            for key, values in fetched.items():
                v = values[0]
                row_dates[(table_name, key)] = v.date() if isinstance(v, datetime) else v
        for key, ref in rows.items():
            when = row_dates.get((table_name, key))
            if when is None and ref.parents:
                # No date of its own (order_items): use the owning row's date.
                inherited = [row_dates.get(p) for p in ref.parents if row_dates.get(p)]
                when = max(inherited) if inherited else None
                row_dates[(table_name, key)] = when
            decisions.append(_decide_row(ref, cls, when, pii.get(table_name, {}), rules, profile, today))
    return decisions


def _keep_of(live: list[tuple[Obligation, date]]) -> set[str] | str:
    keep: set[str] = set()
    for ob, _ in live:
        if ob.keep == "all":
            return "all"
        keep |= ob.keep
    return keep


def _decide_row(ref: RowRef, cls: str | None, row_date: date | None, pii_cols: dict[str, str],
                rules: Rules, profile: Profile, today: date) -> Decision:
    d = Decision(ref.table, ref.key, ref.key_columns, ref.status, cls, "delete", row_date=row_date)

    live: list[tuple[Obligation, date]] = []
    undated: list[Obligation] = []
    for ob in rules.obligations:
        if ob.effect != "retain" or not profile.matches(ob.when):
            continue
        scope = ob.classes(profile)
        if cls is None or (scope != "all" and cls not in scope):
            continue
        start = start_date(ob.start, row_date, today)
        if start is None:
            undated.append(ob)
            continue
        until = add_period(start, ob.period)
        if until > today:
            live.append((ob, until))

    if ref.status == "mention":
        # Someone else's row holding a copy of the subject's identifier.
        d.action, d.redact_columns = "redact", sorted(ref.columns)
        d.reasons = ["dpdp-s12-3"]
        d.note = "another person's record holds a copy of the subject's identifier"
        return d
    if ref.status == "shared":
        d.action, d.redact_columns = "keep_for_other", sorted(ref.columns)
        d.reasons = ["dpdp-s12-3"]
        d.note = "belongs to the subject and another person; kept for the other person"
        return d
    if undated and not live:
        d.action, d.reasons = "review", [o.id for o in undated]
        d.note = "a retention rule applies but the row has no date column to measure it from"
        return d
    if live:
        d.action = "retain"
        d.retain_until = max(u for _, u in live)
        d.reasons = [o.id for o, _ in sorted(live, key=lambda x: x[1], reverse=True)]
        keep = _keep_of(live)
        if keep != "all":
            d.scrub_columns = sorted(c for c, cat in pii_cols.items() if cat not in keep)
            if d.scrub_columns:
                d.note = "kept for the law, but fields the law does not need are scrubbed"
        # Staged retention: find the first date on which an obligation ends and
        # the ones still running need fewer fields.
        for _, until in sorted(live, key=lambda x: x[1]):
            remaining = [(o, u) for o, u in live if u > until]
            if not remaining:
                break
            later = _keep_of(remaining)
            drop = sorted(c for c, cat in pii_cols.items() if (later != "all" and cat not in later)
                          and c not in d.scrub_columns)
            if drop:
                d.next_review, d.next_scrub = until, drop
                break
        return d
    if cls is None:
        action = rules.defaults.get("unclassified", "review")
        d.action = "review" if action == "review" else "delete"
        d.note = "table has no record class; classify it in lopa.yaml"
        return d
    if cls in rules.defaults and rules.defaults[cls] == "review":
        d.action, d.note = "review", f"{cls} rows are reviewed by a person by default"
        return d
    d.reasons = ["dpdp-s12-3"]
    return d
