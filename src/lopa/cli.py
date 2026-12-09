"""Command line: lopa scan | find | plan | erase | verify | ledger | demo | serve | bench."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

from . import __version__, execute, ledger
from . import plan as plan_mod
from .config import Config, analyze
from .db import connect
from .resolve import Subject, resolve

EXIT_ERROR, EXIT_UNSAFE = 1, 2


def _table(rows: list[list], headers: list[str]) -> str:
    rows = [[str(c) for c in r] for r in rows]
    widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in enumerate(headers)]
    line = lambda cells: "  ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()  # noqa: E731
    return "\n".join([line(headers), line(["-" * w for w in widths]), *map(line, rows)])


def _short(name: str) -> str:
    return name[7:] if name.startswith("public.") else name


def _subject(args) -> Subject:
    s = Subject(email=args.email, phone=args.phone, pan=args.pan, aadhaar=args.aadhaar, id=args.id)
    if not any(s.__dict__.values()):
        raise SystemExit("give at least one of --email, --phone, --pan, --aadhaar, --id")
    return s


def _context(cfg: Config, args) -> execute.Context:
    today = date.fromisoformat(args.today) if getattr(args, "today", None) else None
    return execute.Context(rules=cfg.rules(), profile=cfg.profile, tables=cfg.tables, principal=cfg.principal,
                           key=ledger.load_key(), today=today, deep=not getattr(args, "shallow", False))


def cmd_scan(args, cfg: Config) -> int:
    with connect(args.dsn) as conn:
        a = analyze(conn, cfg, args.sample)
    if args.json or args.out:
        doc = {"principal": a.graph.principal, "tables": len(a.catalog.tables),
               "findings": [f.to_dict() for f in a.findings], "links": [l.to_dict() for l in a.graph.links],
               "warnings": a.graph.warnings}
        text = json.dumps(doc, indent=2, default=str)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"wrote {args.out}")
        else:
            print(text)
        return 0
    found = [f for f in a.findings if f.confidence >= args.min_confidence]
    print(f"{len(a.catalog.tables)} tables, {sum(len(t.columns) for t in a.catalog.tables.values())} columns; "
          f"{len(found)} hold personal data. Person table: {_short(a.graph.principal or '?')}\n")
    rows = [[_short(f.table), f.column, f.kind, f"{f.confidence:.2f}", f.source, f.example]
            for f in sorted(found, key=lambda f: (f.table, f.column))]
    print(_table(rows, ["table", "column", "kind", "conf", "evidence", "example (masked)"]))
    inferred = [l for l in a.graph.links if l.source != "declared"]
    declared = len(a.graph.links) - len(inferred)
    print(f"\n{declared} declared foreign keys, {len(inferred)} links found without one:")
    if inferred:
        print(_table([[f"{_short(l.child)}.{l.columns[0]}", _short(l.parent), l.source, f"{l.confidence:.2f}",
                       "-" if l.containment is None else f"{l.containment:.0%}"] for l in inferred],
                     ["column", "points at", "how", "conf", "values found"]))
    for w in a.graph.warnings:
        print(f"warning: {w}")
    return 0


def cmd_find(args, cfg: Config) -> int:
    subject = _subject(args)
    with connect(args.dsn) as conn:
        a = analyze(conn, cfg)
        res = resolve(conn, a.catalog, a.graph, a.findings, subject, principal=cfg.principal, deep=not args.shallow)
    counts = res.counts()
    if args.json:
        print(json.dumps({"principal": res.principal, "counts": counts, "rows": [r.to_dict() for r in res.all_rows()],
                          "identifier_kinds": {k: len(v) for k, v in res.identifiers.items()},
                          "warnings": res.warnings}, indent=2))
        return 0
    if not counts:
        print("No row matches this person.")
        return 0
    statuses = ["subject", "exclusive", "shared", "mention"]
    rows = [[_short(t), *[c.get(s, 0) or "" for s in statuses]] for t, c in sorted(counts.items(), key=lambda x: res.distance.get(x[0], 99))]
    print(_table(rows, ["table", *statuses]))
    kinds = ", ".join(f"{len(v)} {k}" for k, v in sorted(res.identifiers.items()))
    print(f"\nIdentifiers searched for: {kinds}")
    for w in res.warnings:
        print(f"warning: {w}")
    return 0


def _print_plan(p: plan_mod.Plan, rules) -> None:
    s = p.summary()
    print(f"Plan {p.id}  hash {p.hash[:16]}")
    print("Decisions: " + ", ".join(f"{n} {a}" for a, n in sorted(s["decisions"].items())))
    if p.operations:
        print()
        print(_table([[o.op, _short(o.table), len(o.keys), ", ".join(o.columns)] for o in p.operations],
                     ["operation", "table", "rows", "columns"]))
    kept = [d for d in p.decisions if d.action == "retain"]
    if kept:
        print("\nKept because the law requires it:")
        rows = []
        for d in sorted(kept, key=lambda d: (d.table, d.key)):
            law = rules.by_id(d.reasons[0])
            rows.append([_short(d.table), "/".join(d.key), d.retain_until, law.cite() + ("" if law.verified else " (unverified)"),
                         f"{d.next_review}: drop {', '.join(d.next_scrub)}" if d.next_review else ""])
        print(_table(rows, ["table", "row", "until", "main reason", "next step"]))
    reviews = [d for d in p.decisions if d.action == "review"]
    if reviews:
        print(f"\n{len(reviews)} rows need a person to decide (not touched by erase):")
        for d in reviews[:20]:
            print(f"  {_short(d.table)} {'/'.join(d.key)}: {d.note}")
    for w in p.warnings[:20]:
        print(f"warning: {w}")


def cmd_plan(args, cfg: Config) -> int:
    ctx = _context(cfg, args)
    subject = _subject(args)
    with connect(args.dsn) as conn:
        a = analyze(conn, cfg)
        p, res = execute.make_plan(conn, a.catalog, a.findings, a.graph, subject, ctx)
    if not res.rows:
        print("No row matches this person; nothing to plan.")
        return 0
    _print_plan(p, ctx.rules)
    if args.out:
        plan_mod.save(p, args.out)
        print(f"\nwrote {args.out}. Review it, then: lopa erase DSN --plan {args.out} <same identifiers>")
    return 0


def cmd_erase(args, cfg: Config) -> int:
    reviewed = plan_mod.load(args.plan)
    subject = _subject(args)
    ctx = _context(cfg, args)
    s = reviewed["summary"]
    print(f"Plan {reviewed['id']} (hash {reviewed['hash'][:16]}) on database {reviewed['database']}")
    print("Will apply: " + ", ".join(f"{n} rows {op}" for op, n in s["rows_by_operation"].items()))
    if not args.yes:
        if input("Type ERASE to run it: ").strip() != "ERASE":
            print("Nothing changed.")
            return 0
    try:
        receipt = execute.apply(args.dsn, reviewed, subject, ctx, ledger_path=args.ledger or cfg.ledger, force=args.force)
    except execute.PlanMismatch as e:
        print(f"refused: {e}", file=sys.stderr)
        return EXIT_UNSAFE
    except execute.VerificationFailed as e:
        print(f"rolled back: {e}", file=sys.stderr)
        return EXIT_UNSAFE
    print(f"Done. Receipt #{receipt.get('seq', '-')} written to {args.ledger or cfg.ledger}")
    print(json.dumps({k: receipt[k] for k in ("rows", "retained_until", "next_review", "residue_outside_kept_rows")}, default=str))
    return 0


def cmd_verify(args, cfg: Config) -> int:
    subject = _subject(args)
    ctx = _context(cfg, args)
    with connect(args.dsn) as conn:
        a = analyze(conn, cfg)
        ids = {k: {v} for k, v in subject.needles().items()}
        left = execute.residue(conn, a.catalog, a.findings, ids, deep=not args.shallow)
        rows = execute.explain_residue(conn, a.catalog, a.findings, left, ctx)
    if not rows:
        print("No copy of these identifiers found anywhere in the database.")
        return 0
    print(_table([[_short(r["table"]), "/".join(r["key"]), ", ".join(r["columns"]),
                   f"kept until {r['until']} ({r['reason']})" if r["kept_by_law"] else "NOT kept by any rule"]
                  for r in rows], ["table", "row", "columns", "status"]))
    missed = [r for r in rows if not r["kept_by_law"]]
    print(f"\n{len(rows) - len(missed)} copies are kept by law; {len(missed)} are not and should be erased.")
    return EXIT_UNSAFE if missed else 0


def cmd_ledger(args, cfg: Config) -> int:
    path = args.path or cfg.ledger
    ok, n, problem = ledger.verify(path)
    print(f"{path}: {n} entries, chain {'intact' if ok else 'BROKEN: ' + problem}")
    return 0 if ok else EXIT_UNSAFE


def _demo_dsn(args) -> str:
    from . import demo
    data = args.data or str(Path.home() / ".lopa" / "demo-pg")
    server = demo.start_server(data)
    return demo.create_database(server.get_uri(), "dukaan")


def cmd_demo(args, cfg: Config) -> int:
    import psycopg

    from . import demo
    dsn = _demo_dsn(args)
    with psycopg.connect(dsn) as conn:
        counts = demo.generate(conn, users=args.users, seed=args.seed)
        people = conn.execute(
            "SELECT u.email FROM users u WHERE EXISTS (SELECT 1 FROM orders o WHERE o.buyer_id = u.id) "
            "AND EXISTS (SELECT 1 FROM kyc_records k WHERE k.user_id = u.id) ORDER BY u.id LIMIT 3").fetchall()
    print(f"Demo database ready: {sum(counts.values()):,} rows in {len(counts)} tables.")
    print(f"DSN: {dsn}")
    print("The embedded Postgres runs only while this command does. In another terminal, try:")
    print(f"  lopa scan {dsn}")
    for (email,) in people[:1]:
        print(f"  lopa plan {dsn} --email {email} --out plan.json")
    if args.no_serve:
        print("Press Ctrl+C to stop.")
        try:
            import time
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return 0
    from .server import serve
    serve(dsn, cfg, port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_serve(args, cfg: Config) -> int:
    from .server import serve
    dsn = args.dsn or _demo_dsn(args)
    serve(dsn, cfg, port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_bench(args, cfg: Config) -> int:
    from . import bench
    return bench.main(args.rest)


def _subject_flags(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("person (give one or more)")
    g.add_argument("--email")
    g.add_argument("--phone")
    g.add_argument("--pan")
    g.add_argument("--aadhaar")
    g.add_argument("--id", help="primary key in the person table")


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="lopa", description="Find, decide, erase and prove erasure of a person's data.")
    ap.add_argument("--version", action="version", version=f"lopa {__version__}")
    ap.add_argument("--config", help="path to lopa.yaml (default: ./lopa.yaml if present)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("scan", help="find personal-data columns and links")
    p.add_argument("dsn")
    p.add_argument("--sample", type=int, help="rows sampled per table (default 200)")
    p.add_argument("--min-confidence", type=float, default=0.6)
    p.add_argument("--json", action="store_true")
    p.add_argument("--out")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("find", help="list every row that belongs to a person")
    p.add_argument("dsn")
    _subject_flags(p)
    p.add_argument("--shallow", action="store_true", help="search for copies only in columns flagged by the scan")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_find)

    p = sub.add_parser("plan", help="decide what to erase and keep, without changing anything")
    p.add_argument("dsn")
    _subject_flags(p)
    p.add_argument("--out", help="write the plan for review")
    p.add_argument("--today", help="decide as of this date (YYYY-MM-DD)")
    p.add_argument("--shallow", action="store_true")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("erase", help="run a reviewed plan in one verified transaction")
    p.add_argument("dsn")
    p.add_argument("--plan", required=True)
    _subject_flags(p)
    p.add_argument("--ledger", help="ledger file (default from lopa.yaml or lopa-ledger.jsonl)")
    p.add_argument("--today")
    p.add_argument("--shallow", action="store_true")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p.add_argument("--force", action="store_true", help="commit even if identifiers remain outside kept rows")
    p.set_defaults(func=cmd_erase)

    p = sub.add_parser("verify", help="search the whole database for a person's identifiers")
    p.add_argument("dsn")
    _subject_flags(p)
    p.add_argument("--today")
    p.add_argument("--shallow", action="store_true")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("ledger", help="check the receipt chain")
    p.add_argument("action", choices=["verify"])
    p.add_argument("path", nargs="?")
    p.set_defaults(func=cmd_ledger)

    p = sub.add_parser("demo", help="start an embedded Postgres with the demo marketplace")
    p.add_argument("--users", type=int, default=2000)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--data", help="where the embedded Postgres keeps its files")
    p.add_argument("--no-serve", action="store_true", help="keep Postgres up without the dashboard")
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("serve", help="open the dashboard (on the demo if no DSN is given)")
    p.add_argument("dsn", nargs="?")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--data")
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("bench", help="run the benchmarks (see bench/README.md)")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_bench)
    return ap


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["bench"]:  # argparse cannot pass "--flag" through a REMAINDER positional
        from . import bench
        return bench.main(argv[1:])
    args = parser().parse_args(argv)
    try:
        cfg = Config.load(args.config)
        return args.func(args, cfg)
    except KeyboardInterrupt:
        return EXIT_ERROR
    except (ValueError, KeyError, OSError) as e:
        if os.environ.get("LOPA_DEBUG"):
            raise
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
