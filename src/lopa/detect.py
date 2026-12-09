"""Decide which columns hold personal data.

Two independent signals per column:
  * the column name (`phone`, `pan_no`, `encrypted_password`, ...), and
  * the sampled values (how many pass a validator, with checksums).
Names alone over-report (`email_verified` is a boolean); values alone
under-report (an empty `aadhaar` column). Combining them is the point, and the
thresholds below are the ones the benchmark measures.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

import psycopg

from . import ids
from .db import Catalog, Column, Table, sample_rows

CATEGORY = {
    "email": "contact",
    "in_mobile": "contact",
    "aadhaar": "government_id",
    "masked_aadhaar": "government_id",
    "pan": "government_id",
    "voter_id": "government_id",
    "passport": "government_id",
    "driving_licence": "government_id",
    "vehicle_reg": "government_id",
    "gstin": "tax_id",
    "card_number": "financial",
    "bank_account": "financial",
    "upi": "financial",
    "ifsc": "financial",
    "name": "identity",
    "dob": "identity",
    "gender": "identity",
    "photo": "identity",
    "address": "location",
    "pincode": "location",
    "geo": "location",
    "ip_address": "online_id",
    "device_id": "online_id",
    "credential": "credential",
    "health_id": "health",
    "free_text": "free_text",
}

_NAME_RULES = [
    (r"e_?mail(_address|_id)?|mail", "email"),
    (r"phone(_no|_number)?|mobile(_no|_number)?|msisdn|cell(_phone)?|contact_(no|number)|whatsapp(_no|_number)?", "in_mobile"),
    (r"aadhaa?r(_no|_number)?|adhaar|uidai|uid_no", "aadhaar"),
    (r"pan(_no|_number|_card)?", "pan"),
    (r"gstin|gst_(no|number|in)", "gstin"),
    (r"ifsc(_code)?", "ifsc"),
    (r"upi(_id|_address)?|vpa", "upi"),
    (r"passport(_no|_number)?", "passport"),
    (r"voter(_id|_no)?|epic(_no)?", "voter_id"),
    (r"driving_licen[cs]e(_no|_number)?|dl_(no|number)|licen[cs]e_(no|number)", "driving_licence"),
    (r"(bank_)?account_(no|number)|acct_no|bank_account", "bank_account"),
    (r"card_(no|number)|cc_number", "card_number"),
    (r"dob|date_of_birth|birth_?date|birthday", "dob"),
    (
        r"(first|last|middle|full|given|family|legal|display|father|mother|spouse|nominee|contact|customer|user"
        r"|buyer|seller|owner|holder|account_holder|recipient|sender|receiver|applicant|patient|student|employee"
        r"|member|guardian|beneficiary|consignee|billing|shipping|person)_?name"
        r"|surname|username|nickname",
        "name",
    ),
    (r"address(_line)?\d?|street(_address)?|line_?[12]|landmark|locality|house_(no|number)", "address"),
    (r"pin_?code|zip(_?code)?|postal_?code|postcode", "pincode"),
    (r"lat|lng|lon|latitude|longitude|geo(location)?|coordinates", "geo"),
    (r"ip|ip_address|(remote|client|last|current|sign_in|last_sign_in|current_sign_in|login|last_login|signup)_ip|remote_addr", "ip_address"),
    (r"device_id|advertising_id|idfa|gaid|imei|(fcm|push|device)_token", "device_id"),
    (
        r"password|encrypted_password|password_(digest|hash)|otp(_secret)?|(api|secret)_key"
        r"|token|(auth|session|access|refresh|reset_password|confirmation|unlock|remember)_token",
        "credential",
    ),
    (r"gender|sex", "gender"),
    (r"avatar(_url)?|photo(_url)?|selfie(_url)?|profile_(pic|picture|photo)(_url)?|picture", "photo"),
    (r"abha(_no|_number|_address)?|health_id|uhid|mrn|medical_record_(no|number)", "health_id"),
    (r"vehicle_(no|number)|rc_(no|number)|registration_number", "vehicle_reg"),
]
_NAME_RULES = [(re.compile(rf"^(?:{p})$"), kind) for p, kind in _NAME_RULES]

# A column *about* a PII field is not that field: `email_verified`, `phone_count`.
_DESCRIBES_NOT_HOLDS = re.compile(
    r"(_at|_on|_count|_enabled|_verified|_confirmed|_sent|_type|_status|_flag|_visibility|_hash_algorithm|_digest_algorithm|_changed)$|^(is|has|can|should)_"
)

# Table names that hold people. A bare `name` column only counts here.
PERSON_TABLES = {
    "user", "users", "customer", "customers", "account", "accounts", "member", "members",
    "employee", "employees", "staff", "people", "person", "persons", "profile", "profiles",
    "contact", "contacts", "patient", "patients", "student", "students", "driver", "drivers",
    "rider", "riders", "seller", "sellers", "buyer", "buyers", "applicant", "applicants",
    "candidate", "candidates", "lead", "leads", "subscriber", "subscribers", "borrower",
    "borrowers", "beneficiary", "beneficiaries", "nominee", "nominees", "kyc", "kyc_records",
    "user_profiles", "customer_profiles", "addresses", "address", "guardians", "authors",
}

_TEXTISH_KINDS = {"email", "name", "address", "upi", "credential", "photo", "device_id", "gender"}

VALUE_THRESHOLD = 0.6  # share of non-null sampled values that must pass a validator
EMBED_THRESHOLD = 0.05  # share of rows in a text/json column with an identifier inside


@dataclass
class Finding:
    table: str
    column: str
    kind: str
    category: str
    confidence: float
    source: str  # "name", "value", "name+value" or "embedded"
    match_rate: float
    sampled: int
    example: str = ""  # masked, never the raw value

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def snake(name: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def name_kind(column: str) -> str | None:
    n = snake(column)
    if _DESCRIBES_NOT_HOLDS.search(n):
        return None
    for pattern, kind in _NAME_RULES:
        if pattern.match(n):
            return kind
    # Prefixed forms like billing_phone, shipping_address, owner_email.
    parts = n.split("_")
    for i in range(1, len(parts)):
        tail = "_".join(parts[i:])
        for pattern, kind in _NAME_RULES:
            if pattern.match(tail) and kind != "gender":
                return kind
    return None


def is_person_table(table: Table) -> bool:
    return table.short.split(".")[-1].lower() in PERSON_TABLES


def mask(value: str) -> str:
    v = value.strip()
    if "@" in v:
        user, _, domain = v.partition("@")
        return f"{user[:1]}***@{domain}"
    if len(v) <= 4:
        return "*" * len(v)
    return f"{v[:2]}{'*' * (len(v) - 4)}{v[-2:]}"


def _type_fits(column: Column, kind: str) -> bool:
    t = column.type
    if t in ("boolean",) or t.startswith("timestamp") or t in ("date", "interval"):
        return kind == "dob" and t == "date"
    if kind in _TEXTISH_KINDS and not (column.is_text or column.is_json or t.endswith("[]")):
        return False
    return True


def _strings(raw: str | None, is_json: bool) -> list[str]:
    if raw is None:
        return []
    if not is_json:
        return [raw]
    try:
        doc = json.loads(raw)
    except ValueError:
        return [raw]
    out: list[str] = []
    stack = [doc]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
        elif node is not None and not isinstance(node, bool):
            out.append(str(node))
    return out


def classify_column(table: Table, column: Column, values: list[str | None]) -> Finding | None:
    hinted = name_kind(column.name)
    if hinted == "name" or (hinted is None and snake(column.name) == "name"):
        if hinted is None and not is_person_table(table):
            hinted = None
        else:
            hinted = "name"
    if hinted and not _type_fits(column, hinted):
        hinted = None

    present = [v for v in values if v not in (None, "")]
    best_kind, best_rate, example = None, 0.0, ""
    if present and not column.is_json:
        counts: dict[str, int] = {}
        first: dict[str, str] = {}
        for v in present:
            kind = ids.identify(v)
            if kind:
                counts[kind] = counts.get(kind, 0) + 1
                first.setdefault(kind, v)
        if counts:
            best_kind = max(counts, key=counts.get)
            best_rate = counts[best_kind] / len(present)
            example = mask(first[best_kind])

    def finding(kind, confidence, source, rate=best_rate, ex=example):
        return Finding(table.name, column.name, kind, CATEGORY[kind], round(confidence, 3), source,
                       round(rate, 3), len(present), ex)

    if best_kind and best_rate >= VALUE_THRESHOLD:
        agrees = hinted == best_kind or (hinted == "in_mobile" and best_kind == "in_mobile")
        if best_kind in ids.STRONG:
            return finding(best_kind, 0.99 if agrees else 0.95, "name+value" if agrees else "value")
        if agrees:
            return finding(best_kind, 0.95, "name+value")
        # Shape-only matches without a name hint are weaker evidence.
        weak = {"in_mobile": 0.7, "ip_address": 0.85, "voter_id": 0.6, "passport": 0.6,
                "vehicle_reg": 0.6, "pincode": 0.3}
        if hinted:
            return finding(hinted, 0.6, "name")
        if weak.get(best_kind, 0) >= 0.6:
            return finding(best_kind, weak[best_kind], "value")

    if hinted:
        # A name hint with values that clearly contradict it (e.g. `pan` holding
        # "frying pan") is dropped; an empty or unsampled column keeps the hint.
        if present and best_kind is None and hinted in ("aadhaar", "pan", "gstin", "email", "upi", "ifsc"):
            return None
        return finding(hinted, 0.6, "name", rate=best_rate if best_kind == hinted else 0.0, ex="")

    if column.is_text or column.is_json:
        rows_with = 0
        kinds: set[str] = set()
        ex = ""
        for raw in values:
            found = []
            for s in _strings(raw, column.is_json):
                found.extend(ids.find_in_text(s))
            if found:
                rows_with += 1
                kinds.update(k for k, _ in found)
                ex = ex or mask(found[0][1])
        if values and rows_with:
            share = rows_with / len(values)
            conf = 0.8 if share >= EMBED_THRESHOLD else 0.5
            f = Finding(table.name, column.name, "free_text", "free_text", conf, "embedded",
                        round(share, 3), len(present), ex)
            f.kind = "free_text:" + "+".join(sorted(kinds))
            return f
    return None


def scan(conn: psycopg.Connection, catalog: Catalog, sample: int = 200) -> list[Finding]:
    findings: list[Finding] = []
    for table in catalog.tables.values():
        rows = sample_rows(conn, table, sample) if sample else []
        for column in table.columns.values():
            values = [r[column.name] for r in rows]
            f = classify_column(table, column, values)
            if f:
                findings.append(f)
    return findings


def category_of(kind: str) -> str:
    return CATEGORY.get(kind.split(":", 1)[0], "free_text")
