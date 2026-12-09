"""Benchmarks. Every number in the README comes from `lopa bench all`.

  ids      identifier detection on a generated corpus, against Microsoft Presidio
  links    finding foreign keys again from names alone, on 9 real app schemas
  erasure  lopa against two common ways of deleting a user, on the demo database
  scale    timings on a larger demo database

Results go to bench/results/<name>.json and bench/results/summary.md.
"""

from __future__ import annotations

import argparse
import csv
import json
import platform
import random
import statistics
import time
from datetime import date
from pathlib import Path

import psycopg

from . import __version__, db, demo, detect, execute, graph, ids, policy, schemas
from .config import Config, analyze
from .resolve import Subject, resolve

ROOT = Path("bench")
RESULTS = ROOT / "results"
TODAY = date(2026, 12, 9)


def _server(data: str):
    return demo.start_server(data)


def _write(name: str, doc: dict) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    doc = {"benchmark": name, "lopa_version": __version__, "python": platform.python_version(),
           "machine": f"{platform.system()} {platform.machine()}", **doc}
    (RESULTS / f"{name}.json").write_text(json.dumps(doc, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"wrote {RESULTS / name}.json")


def _prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": round(p, 4), "recall": round(r, 4), "f1": round(f, 4)}


# ---------- ids ---------------------------------------------------------------

def _corpus(rng: random.Random, n: int) -> list[tuple[str, str | None]]:
    """(value, true kind or None). Negatives are chosen to look like the real thing."""
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    out: list[tuple[str, str | None]] = []
    for _ in range(n):
        a = demo.fake_aadhaar(rng)
        out.append((rng.choice([a, f"{a[:4]} {a[4:8]} {a[8:]}"]), "aadhaar"))
        bad = a[:-1] + str((int(a[-1]) + rng.randint(1, 9)) % 10)
        out.append((bad, None))  # 12-digit reference number, wrong check digit
        pan = demo.fake_pan(rng, rng.choice(demo.LAST), holder=rng.choice("PCFHT"))
        out.append((pan, "pan"))
        out.append((pan[:3] + rng.choice("DEIKMNOQRSUVWXYZ") + pan[4:], None))  # SKU with an impossible holder type
        g = demo.fake_gstin(rng, f"{rng.randint(1, 37):02d}", demo.fake_pan(rng, "X", holder="C"))
        out.append((g, "gstin"))
        out.append((g[:-1] + rng.choice([c for c in letters + "0123456789" if c != g[-1]]), None))
        m = demo.fake_mobile(rng)
        out.append((rng.choice([m, "+91 " + m, f"+91-{m[:5]}-{m[5:]}", "0" + m]), "in_mobile"))
        out.append((str(rng.randint(1, 5)) + "".join(str(rng.randint(0, 9)) for _ in range(9)), None))
        out.append((f"0{rng.choice(['11', '22', '80', '120'])}-{rng.randint(2000000, 29999999)}", None))  # landline
        name = f"{rng.choice(demo.FIRST).lower()}.{rng.choice(demo.LAST).lower()}{rng.randint(1, 999)}"
        out.append((f"{name}@{rng.choice(['gmail.com', 'yahoo.co.in', 'company.in'])}", "email"))
        out.append((f"{name}@{rng.choice(demo.UPI_HANDLES)}", "upi"))
        out.append(("".join(rng.choice("abcdef0123456789") for _ in range(32)), None))  # token
        out.append((f"{rng.choice('ABCDEFGHJKLMNPRSTUVWY')}{rng.randint(1, 9)}{rng.randint(0, 9)}{rng.randint(1000, 9999)}{rng.randint(1, 9)}", "passport"))
        out.append(("".join(rng.choice(letters) for _ in range(3)) + f"{rng.randint(0, 9999999):07d}", "voter_id"))
        out.append((f"{rng.choice(['UP', 'DL', 'MH', 'KA', 'TN'])}{rng.randint(1, 99):02d}{rng.choice(letters)}{rng.choice(letters)}{rng.randint(1000, 9999)}", "vehicle_reg"))
    return out


_PRESIDIO = {"aadhaar": "IN_AADHAAR", "pan": "IN_PAN", "gstin": "IN_GSTIN", "in_mobile": "PHONE_NUMBER",
             "email": "EMAIL_ADDRESS", "passport": "IN_PASSPORT", "voter_id": "IN_VOTER", "vehicle_reg": "IN_VEHICLE_REGISTRATION"}


def bench_ids(args) -> dict:
    rng = random.Random(args.seed)
    corpus = _corpus(rng, args.n)
    kinds = sorted({k for _, k in corpus if k})
    lopa_counts = {k: [0, 0, 0] for k in kinds}
    for value, truth in corpus:
        got = ids.identify(value)
        if got == "masked_aadhaar":
            got = None
        for k in kinds:
            tp, fp, fn = got == k and truth == k, got == k and truth != k, truth == k and got != k
            lopa_counts[k][0] += tp
            lopa_counts[k][1] += fp
            lopa_counts[k][2] += fn
    result = {"n_values": len(corpus), "seed": args.seed, "lopa": {k: _prf(*v) for k, v in lopa_counts.items()}}

    try:
        from presidio_analyzer import predefined_recognizers as pr
        recs = {
            "aadhaar": pr.InAadhaarRecognizer(), "pan": pr.InPanRecognizer(), "gstin": pr.InGstinRecognizer(),
            "in_mobile": pr.PhoneRecognizer(supported_regions=["IN"]), "email": pr.EmailRecognizer(),
            "passport": pr.InPassportRecognizer(), "voter_id": pr.InVoterRecognizer(),
            "vehicle_reg": pr.InVehicleRegistrationRecognizer(),
        }
        import importlib.metadata as md
        result["presidio_version"] = md.version("presidio-analyzer")
        for threshold in (0.0, 0.5):
            counts = {k: [0, 0, 0] for k in recs}
            for value, truth in corpus:
                for k, rec in recs.items():
                    hits = rec.analyze(value, entities=rec.supported_entities, nlp_artifacts=None)
                    found = any(h.score > threshold and h.start == 0 and h.end == len(value) for h in hits) or \
                        (k == "in_mobile" and any(h.score > threshold for h in hits))
                    counts[k][0] += found and truth == k
                    counts[k][1] += found and truth != k
                    counts[k][2] += truth == k and not found
            result[f"presidio_score_above_{threshold}"] = {k: _prf(*v) for k, v in counts.items()}
    except ImportError:
        result["presidio"] = "not installed (pip install 'lopa[bench]')"
    _write("ids", result)
    return result


# ---------- links -------------------------------------------------------------

def _name_findings(catalog: db.Catalog) -> list[detect.Finding]:
    out = []
    for t in catalog.tables.values():
        for c in t.columns.values():
            f = detect.classify_column(t, c, [])
            if f:
                out.append(f)
    return out


def _reach(links: list[graph.Link], principal: str, catalog: db.Catalog) -> int:
    """Tables with a chain of links to the person table(s)."""
    from .resolve import distances
    g = graph.Graph(links=links)
    also = [l.parent for l in graph.co_principals(g, catalog, principal)]
    return len(distances(g, principal, also)) - 1 - len(set(also))


def bench_links(args) -> dict:
    srv = _server(args.pgdata)
    rows, per_app = [], {}
    audit_dir = ROOT / "audit"
    audit_dir.mkdir(parents=True, exist_ok=True)
    for src in schemas.SOURCES:
        if args.only and src.name not in args.only:
            continue
        text, digest = schemas.fetch(src, ROOT / "cache")
        stmts, parse = (schemas.rails_to_sql(text) if src.path.endswith(".rb") else (schemas.structure_statements(text), {}))
        dsn = demo.create_database(srv.get_uri(), f"bench_{src.name}")
        with psycopg.connect(dsn, autocommit=True) as c:
            load = schemas.load(c, stmts)
        with db.connect(dsn) as conn:
            catalog = db.load_catalog(conn)
        findings = _name_findings(catalog)
        contact = {f.table for f in findings if f.category == "contact"}
        principal = graph.guess_principal(catalog, contact)
        declared = {(fk.table, fk.columns[0], fk.ref_table) for fk in catalog.foreign_keys if len(fk.columns) == 1}
        inferred_links = graph.name_links(catalog, principal, set())
        inferred = {(l.child, l.columns[0], l.parent) for l in inferred_links}
        _, poly_warnings = graph.polymorphic_links(None, catalog)
        id_cols = [(t.name, c) for t in catalog.tables.values() for c in t.columns
                   if graph._ID_SUFFIX.match(c) and c not in t.primary_key]
        with_fk = {(fk.table, fk.columns[0]) for fk in catalog.foreign_keys}
        tp = len(inferred & declared)
        hidden = sorted(inferred - declared)
        declared_links = graph.declared_links(catalog)
        reach_declared = _reach(declared_links, principal, catalog) if principal else 0
        reach_all = _reach(declared_links + [l for l in inferred_links if (l.child, l.columns[0], l.parent) not in declared],
                           principal, catalog) if principal else 0

        audit = audit_dir / f"links_{src.name}.csv"
        labels = {}
        if audit.exists():
            for r in csv.DictReader(audit.open(encoding="utf-8")):
                if r.get("label", "").strip().lower() in ("yes", "no"):
                    labels[(r["table"], r["column"], r["points_at"])] = r["label"].strip().lower() == "yes"
        else:
            sample = random.Random(7).sample(hidden, min(30, len(hidden)))
            with audit.open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["table", "column", "points_at", "label"])
                for child, col, parent in sample:
                    w.writerow([child, col, parent, ""])

        app = {
            "split": src.split, "repo": src.repo, "commit": src.sha, "file": src.path, "sha256": digest, "license": src.license,
            "load": load, "parse": parse, "tables": len(catalog.tables),
            "columns": sum(len(t.columns) for t in catalog.tables.values()),
            "id_columns": len(id_cols),
            "id_columns_with_declared_fk": sum(1 for x in id_cols if x in with_fk),
            "declared_fks": len(declared), "inferred": len(inferred),
            "inferred_matching_declared": tp,
            "recall_of_declared": round(tp / len(declared), 4) if declared else None,
            "inferred_not_declared": len(hidden),
            "polymorphic_pairs": len(poly_warnings),
            "principal": principal,
            "tables_reaching_principal_declared_only": reach_declared,
            "tables_reaching_principal_with_inferred": reach_all,
            "personal_data_columns_by_name": len(findings),
            "missed_declared_sample": [f"{c}.{col} -> {p}" for c, col, p in sorted(declared - inferred)[:8]],
            "audit_labels": len(labels),
            "audit_precision_of_hidden": round(sum(labels.values()) / len(labels), 4) if labels else None,
        }
        per_app[src.name] = app
        rows.append(src.name)
        print(f"{src.name:16} declared={len(declared):5} recall={app['recall_of_declared']} hidden={len(hidden):5} "
              f"poly={len(poly_warnings):4} reach {reach_declared}->{reach_all}")
    def pooled(split):
        apps = [a for a in per_app.values() if a["split"] == split]
        d = sum(a["declared_fks"] for a in apps)
        return round(sum(a["inferred_matching_declared"] for a in apps) / d, 4) if d else None
    result = {"apps": per_app, "pooled_recall_of_declared": {"dev": pooled("dev"), "heldout": pooled("heldout")},
              "note": "Schemas only, no data: links are inferred from names, so value checks are not used here. "
                      "Inferred links that are not declared are unlabeled until bench/audit/*.csv is filled in by a person."}
    _write("links", result)
    return result


# ---------- erasure -----------------------------------------------------------

OWNER_COLUMNS = {  # ground truth for the demo schema, written from demo.SCHEMA, not from lopa's resolver
    "users": ["id"], "addresses": ["user_id"], "kyc_records": ["user_id"], "orders": ["buyer_id"],
    "reviews": ["author_id"], "review_replies": ["author_id"], "messages": ["sender_id", "recipient_id"],
    "follows": ["follower_id", "followed_id"], "support_tickets": ["user_id"], "audit_log": ["actor_id"],
    "sessions": ["user_id"], "referrals": ["referrer_id"], "wishlists": ["user_id"],
}
RECORD_TABLES = {"orders", "order_items", "invoices", "payments", "audit_log"}


def _identifiers(conn, uid: int) -> dict[str, set[str]]:
    """The person's identifiers read straight from the columns the demo writes them to."""
    out: dict[str, set[str]] = {"email": set(), "in_mobile": set(), "pan": set(), "aadhaar": set(), "upi": set()}
    email, phone, pan = conn.execute("SELECT email, phone, pan FROM users WHERE id = %s", (uid,)).fetchone()
    out["email"].add(email.lower())
    out["in_mobile"].add(ids.normalize_mobile(phone))
    out["pan"].add(pan)
    for (a,) in conn.execute("SELECT aadhaar FROM kyc_records WHERE user_id = %s AND aadhaar IS NOT NULL", (uid,)):
        out["aadhaar"].add(a)
    for (u,) in conn.execute("SELECT p.upi_vpa FROM payments p JOIN orders o ON o.id = p.order_id "
                             "WHERE o.buyer_id = %s AND p.upi_vpa IS NOT NULL", (uid,)):
        out["upi"].add(u.lower())
    return out


def _copies(conn, identifiers: dict[str, set[str]]) -> dict[str, int]:
    """Copies of the identifiers in every text and json column of every table, by table.

    Written separately from lopa's own search so lopa is not graded by itself."""
    out: dict[str, int] = {}
    cols = conn.execute("""SELECT table_name, column_name FROM information_schema.columns
                           WHERE table_schema = 'public' AND data_type IN ('text', 'character varying', 'jsonb', 'json')""").fetchall()
    for table, col in cols:
        clauses, params = [], []
        for kind, values in identifiers.items():
            for v in values:
                if kind in ("in_mobile", "aadhaar"):
                    clauses.append(f"regexp_replace(\"{col}\"::text, '[^0-9]', '', 'g') LIKE %s")
                else:
                    clauses.append(f"\"{col}\"::text ILIKE %s")
                params.append(f"%{v}%")
        if not clauses:
            continue
        n = conn.execute(f'SELECT count(*) FROM "{table}" WHERE {" OR ".join(clauses)}', params).fetchone()[0]
        if n:
            out[table] = out.get(table, 0) + n
    return out


def _others_rows(conn, subjects: set[int]) -> int:
    """Rows that belong at least in part to someone who did not ask to be erased."""
    total = 0
    for table, cols in OWNER_COLUMNS.items():
        if table == "users":
            continue
        cond = " OR ".join(f"({c} IS NOT NULL AND NOT ({c} = ANY(%s)))" for c in cols)
        total += conn.execute(f"SELECT count(*) FROM {table} WHERE {cond}", [list(subjects)] * len(cols)).fetchone()[0]
    # Replies other people wrote under a subject's review.
    return total


def _records(conn, subjects: set[int]) -> int:
    """Order, invoice and payment rows of the subjects: kept by tax and company law in the default rules."""
    q = """SELECT (SELECT count(*) FROM orders WHERE buyer_id = ANY(%(s)s))
            + (SELECT count(*) FROM invoices i JOIN orders o ON o.id = i.order_id WHERE o.buyer_id = ANY(%(s)s))
            + (SELECT count(*) FROM payments p JOIN orders o ON o.id = p.order_id WHERE o.buyer_id = ANY(%(s)s))"""
    return conn.execute(q, {"s": list(subjects)}).fetchone()[0]


def _declared_cascade(dsn: str, uid: int, catalog: db.Catalog) -> None:
    """Delete the user and, recursively, everything that points at it through a
    declared foreign key: what ON DELETE CASCADE everywhere, or an ORM's
    dependent-destroy over declared associations, would do."""
    with psycopg.connect(dsn) as conn:
        doomed: dict[str, set] = {"public.users": {uid}}
        frontier = [("public.users", uid)]
        while frontier:
            table, key = frontier.pop()
            for fk in catalog.foreign_keys:
                if fk.ref_table != table or len(fk.columns) != 1:
                    continue
                child = catalog.tables[fk.table]
                kc = child.primary_key or tuple(child.columns)
                rows = conn.execute(f'SELECT {", ".join(kc)} FROM {fk.table} WHERE "{fk.columns[0]}" = %s', (key,)).fetchall()
                for r in rows:
                    k = r[0] if len(kc) == 1 else tuple(r)
                    if k not in doomed.setdefault(fk.table, set()):
                        doomed[fk.table].add(k)
                        if len(kc) == 1:
                            frontier.append((fk.table, k))
        from .plan import _delete_order
        order = _delete_order(graph.Graph(links=graph.declared_links(catalog)), set(doomed))
        for table in order:
            t = catalog.tables[table]
            kc = t.primary_key or tuple(t.columns)
            keys = list(doomed[table])
            if len(kc) == 1:
                conn.execute(f'DELETE FROM {table} WHERE "{kc[0]}" = ANY(%s)', (keys,))
            else:
                for k in keys:
                    conn.execute(f'DELETE FROM {table} WHERE ({", ".join(kc)}) = ({", ".join(["%s"] * len(kc))})', k)


def _anonymize_account(dsn: str, uid: int, catalog: db.Catalog) -> None:
    """Scrub only the account row: what many apps ship as "delete my account"."""
    with psycopg.connect(dsn) as conn:
        conn.execute("UPDATE users SET full_name = 'Deleted user', email = 'deleted-' || id || '@example.invalid', "
                     "phone = NULL, pan = NULL, dob = NULL, gender = NULL, last_login_ip = NULL WHERE id = %s", (uid,))


def _lopa(dsn: str, uid: int, catalog: db.Catalog, state: dict) -> None:
    c = execute.Context(rules=policy.Rules.load(), key=b"bench" * 8, today=TODAY)
    with db.connect(dsn) as conn:
        if "analysis" not in state:
            state["analysis"] = analyze(conn, Config())
        a = state["analysis"]
        p, _ = execute.make_plan(conn, a.catalog, a.findings, a.graph, Subject(id=str(uid)), c)
    execute.apply(dsn, p.to_dict(), Subject(id=str(uid)), c)


def bench_erasure(args) -> dict:
    srv = _server(args.pgdata)
    out = {"users": args.users, "subjects": args.subjects, "seed": args.seed, "today": TODAY, "strategies": {}}
    for name in ("declared_cascade", "anonymize_account", "lopa"):
        dsn = demo.create_database(srv.get_uri(), f"erase_{name}")
        with psycopg.connect(dsn) as conn:
            demo.generate(conn, users=args.users, seed=args.seed)
            pool = [r[0] for r in conn.execute("SELECT DISTINCT buyer_id FROM orders ORDER BY 1")]
        subjects = sorted(random.Random(args.seed).sample(pool, args.subjects))
        with psycopg.connect(dsn, autocommit=True) as conn:
            catalog = db.load_catalog(conn)
            idents = {uid: _identifiers(conn, uid) for uid in subjects}
            others_before = _others_rows(conn, set(subjects))
            records_before = _records(conn, set(subjects))
        failures, seconds, state = 0, [], {}
        for uid in subjects:
            t0 = time.perf_counter()
            try:
                if name == "declared_cascade":
                    _declared_cascade(dsn, uid, catalog)
                elif name == "anonymize_account":
                    _anonymize_account(dsn, uid, catalog)
                else:
                    _lopa(dsn, uid, catalog, state)
            except Exception as e:  # noqa: BLE001 - a failed erasure is a result, not a crash
                failures += 1
                print(f"  {name} failed for user {uid}: {str(e).splitlines()[0][:100]}")
            seconds.append(time.perf_counter() - t0)
        with psycopg.connect(dsn, autocommit=True) as conn:
            copies_record, copies_other = 0, 0
            for uid in subjects:
                for table, n in _copies(conn, idents[uid]).items():
                    if table in RECORD_TABLES:
                        copies_record += n
                    else:
                        copies_other += n
            others_after = _others_rows(conn, set(subjects))
            records_after = _records(conn, set(subjects))
        out["strategies"][name] = {
            "failed_erasures": failures,
            "copies_left_outside_record_tables": copies_other,
            "copies_left_in_record_tables": copies_record,
            "other_peoples_rows_destroyed": others_before - others_after,
            "tax_and_company_records_destroyed": records_before - records_after,
            "median_seconds_per_person": round(statistics.median(seconds), 4),
        }
        print(f"{name:18} {out['strategies'][name]}")
    _write("erasure", out)
    return out


# ---------- scale -------------------------------------------------------------

def bench_scale(args) -> dict:
    srv = _server(args.pgdata)
    out = {"runs": []}
    for users in args.sizes:
        dsn = demo.create_database(srv.get_uri(), f"scale_{users}")
        t0 = time.perf_counter()
        with psycopg.connect(dsn) as conn:
            counts = demo.generate(conn, users=users, seed=args.seed)
            pool = [r[0] for r in conn.execute("SELECT DISTINCT buyer_id FROM orders ORDER BY 1")]
        gen = time.perf_counter() - t0
        with db.connect(dsn) as conn:
            t0 = time.perf_counter()
            a = analyze(conn, Config())
            scan = time.perf_counter() - t0
            resolve_s, plan_s = [], []
            c = execute.Context(rules=policy.Rules.load(), key=b"bench" * 8, today=TODAY)
            for uid in random.Random(args.seed).sample(pool, args.subjects):
                t0 = time.perf_counter()
                resolve(conn, a.catalog, a.graph, a.findings, Subject(id=str(uid)))
                resolve_s.append(time.perf_counter() - t0)
                t0 = time.perf_counter()
                execute.make_plan(conn, a.catalog, a.findings, a.graph, Subject(id=str(uid)), c)
                plan_s.append(time.perf_counter() - t0)
        apply_s = []
        for uid in random.Random(args.seed + 1).sample(pool, min(5, len(pool))):
            with db.connect(dsn) as conn:
                p, _ = execute.make_plan(conn, a.catalog, a.findings, a.graph, Subject(id=str(uid)), c)
            t0 = time.perf_counter()
            execute.apply(dsn, p.to_dict(), Subject(id=str(uid)), c)
            apply_s.append(time.perf_counter() - t0)

        def pct(xs, q):
            xs = sorted(xs)
            return round(xs[min(len(xs) - 1, int(q * len(xs)))], 3)
        run = {"users": users, "rows": sum(counts.values()), "generate_s": round(gen, 1), "scan_s": round(scan, 2),
               "resolve_p50_s": pct(resolve_s, 0.5), "resolve_p95_s": pct(resolve_s, 0.95),
               "plan_p50_s": pct(plan_s, 0.5), "plan_p95_s": pct(plan_s, 0.95),
               "erase_p50_s": pct(apply_s, 0.5), "subjects": args.subjects}
        out["runs"].append(run)
        print(run)
    _write("scale", out)
    return out


# ---------- summary -----------------------------------------------------------

def summary() -> str:
    def load(name):
        p = RESULTS / f"{name}.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    lines = ["# Benchmark results", "", "Generated by `lopa bench summary` from bench/results/*.json. Do not edit by hand.", ""]
    ids_r = load("ids")
    if ids_r:
        lines += ["## Identifier detection (single values)", "",
                  f"{ids_r['n_values']:,} generated values, seed {ids_r['seed']}; negatives are look-alikes "
                  f"(wrong check digit, impossible PAN holder type, landlines, tokens).", "",
                  "| kind | lopa P | lopa R | Presidio P | Presidio R |", "|---|---|---|---|---|"]
        pres = ids_r.get("presidio_score_above_0.0", {})
        for k, v in ids_r["lopa"].items():
            p = pres.get(k)
            lines.append(f"| {k} | {v['precision']:.3f} | {v['recall']:.3f} | "
                         f"{format(p['precision'], '.3f') if p else '-'} | {format(p['recall'], '.3f') if p else '-'} |")
        lines.append("")
    links_r = load("links")
    if links_r:
        lines += ["## Links in real app schemas", "",
                  "| app | tables | declared FKs | `*_id` columns with a declared FK | recall of declared FKs from names | "
                  "links found that are not declared | polymorphic pairs | tables linked to the person table: declared only -> with inferred |",
                  "|---|---|---|---|---|---|---|---|"]
        for name, a in links_r["apps"].items():
            cov = a["id_columns_with_declared_fk"] / a["id_columns"] if a["id_columns"] else 0
            lines.append(f"| {name}{' (held out)' if a['split'] == 'heldout' else ''} | {a['tables']} | {a['declared_fks']} | {cov:.0%} | {'none declared' if a['recall_of_declared'] is None else format(a['recall_of_declared'], '.1%')} | "
                         f"{a['inferred_not_declared']} | {a['polymorphic_pairs']} | "
                         f"{a['tables_reaching_principal_declared_only']} -> {a['tables_reaching_principal_with_inferred']} |")
        pr = links_r["pooled_recall_of_declared"]
        lines += ["", f"Pooled recall of declared keys: {pr['dev']:.1%} on the 9 apps the rules were tuned on, "
                      f"{pr['heldout']:.1%} on the 6 held-out apps.", ""]
    er = load("erasure")
    if er:
        lines += ["## Erasure strategies on the demo database", "",
                  f"{er['subjects']} people erased from a {er['users']:,}-user demo database (seed {er['seed']}).", "",
                  "| strategy | failed | copies left outside record tables | copies left in record tables | "
                  "other people's rows destroyed | tax/company records destroyed | median s/person |",
                  "|---|---|---|---|---|---|---|"]
        for name, s in er["strategies"].items():
            lines.append(f"| {name} | {s['failed_erasures']} | {s['copies_left_outside_record_tables']} | "
                         f"{s['copies_left_in_record_tables']} | {s['other_peoples_rows_destroyed']} | "
                         f"{s['tax_and_company_records_destroyed']} | {s['median_seconds_per_person']} |")
        lines.append("")
    sc = load("scale")
    if sc:
        lines += ["## Scale", "", "| users | rows | scan s | resolve p50/p95 s | plan p50/p95 s | erase p50 s |",
                  "|---|---|---|---|---|---|"]
        for r in sc["runs"]:
            lines.append(f"| {r['users']:,} | {r['rows']:,} | {r['scan_s']} | {r['resolve_p50_s']} / {r['resolve_p95_s']} | "
                         f"{r['plan_p50_s']} / {r['plan_p95_s']} | {r['erase_p50_s']} |")
        lines.append(f"\nMachine: {sc['machine']}, Python {sc['python']}, embedded Postgres 16.")
    text = "\n".join(lines) + "\n"
    (RESULTS / "summary.md").write_text(text, encoding="utf-8")
    return text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lopa bench")
    ap.add_argument("--pgdata", default=str(Path.home() / ".lopa" / "bench-pg"))
    sub = ap.add_subparsers(dest="what", required=True)
    p = sub.add_parser("ids")
    p.add_argument("--n", type=int, default=500)
    p.add_argument("--seed", type=int, default=2026)
    p = sub.add_parser("links")
    p.add_argument("--only", nargs="*")
    p = sub.add_parser("erasure")
    p.add_argument("--users", type=int, default=1000)
    p.add_argument("--subjects", type=int, default=30)
    p.add_argument("--seed", type=int, default=2026)
    p = sub.add_parser("scale")
    p.add_argument("--sizes", type=int, nargs="+", default=[2000, 20000])
    p.add_argument("--subjects", type=int, default=30)
    p.add_argument("--seed", type=int, default=2026)
    sub.add_parser("summary")
    sub.add_parser("all")
    args = ap.parse_args(argv)
    if args.what == "all":
        for name in ("ids", "links", "erasure", "scale"):
            main(["--pgdata", args.pgdata, name])
        print(summary())
        return 0
    if args.what == "summary":
        print(summary())
        return 0
    {"ids": bench_ids, "links": bench_links, "erasure": bench_erasure, "scale": bench_scale}[args.what](args)
    return 0
