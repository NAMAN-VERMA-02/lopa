"""End-to-end tests on the demo marketplace in a real Postgres."""

from datetime import date

import psycopg
import pytest

from lopa import cli, db, demo, execute, ledger, policy
from lopa.config import Config, analyze
from lopa.resolve import Subject, resolve

TODAY = date(2026, 12, 9)


def ctx(**kw):
    return execute.Context(rules=policy.Rules.load(), key=b"k" * 32, today=TODAY, **kw)


def pick(dsn, where):
    with psycopg.connect(dsn) as c:
        row = c.execute(f"SELECT u.id, u.email FROM users u WHERE {where} ORDER BY u.id LIMIT 1").fetchone()
    assert row, f"demo data has no user matching {where}"
    return row


RICH = """EXISTS (SELECT 1 FROM orders o WHERE o.buyer_id = u.id)
  AND EXISTS (SELECT 1 FROM kyc_records k WHERE k.user_id = u.id)
  AND EXISTS (SELECT 1 FROM reviews r JOIN review_replies rr ON rr.review_id = r.id
              WHERE r.author_id = u.id AND rr.author_id <> u.id)
  AND EXISTS (SELECT 1 FROM messages m WHERE m.sender_id = u.id AND m.recipient_id <> u.id)"""


@pytest.fixture()
def shop(fresh_db):
    with psycopg.connect(fresh_db) as c:
        demo.generate(c, users=250, seed=11)
    return fresh_db


def test_scan_finds_the_planted_personal_data(dukaan):
    with db.connect(dukaan) as conn:
        a = analyze(conn, Config())
    got = {(f.table[7:], f.column): f.kind for f in a.findings if f.confidence >= 0.6}
    for key, kind in {("users", "email"): "email", ("kyc_records", "aadhaar"): "aadhaar",
                      ("orders", "customer_email"): "email", ("payments", "upi_vpa"): "upi",
                      ("sessions", "token"): "credential", ("users", "pan"): "pan"}.items():
        assert got.get(key) == kind, key
    assert got[("support_tickets", "body")].startswith("free_text:")
    assert ("products", "name") not in got


def test_hidden_links_are_found_and_checked_against_data(dukaan):
    with db.connect(dukaan) as conn:
        a = analyze(conn, Config())
    inferred = {(l.child[7:], l.columns[0], l.parent[7:]) for l in a.graph.links if l.source != "declared"}
    assert inferred == {("orders", "buyer_id", "users"), ("reviews", "author_id", "users"),
                        ("audit_log", "actor_id", "users"), ("notifications", "recipient_id", "users"),
                        ("notifications", "recipient_id", "sellers")}
    assert all(l.containment == 1.0 for l in a.graph.links if l.source != "declared")
    assert a.graph.principal == "public.users"


def test_ownership_keeps_other_peoples_rows_out(dukaan):
    uid, email = pick(dukaan, RICH)
    with db.connect(dukaan) as conn:
        a = analyze(conn, Config())
        res = resolve(conn, a.catalog, a.graph, a.findings, Subject(email=email))
        others = {str(r[0]) for r in conn.execute(
            "SELECT rr.id FROM review_replies rr JOIN reviews r ON r.id = rr.review_id "
            "WHERE r.author_id = %s AND rr.author_id <> %s", (uid, uid))}
    replies = res.rows.get("public.review_replies", {})
    assert not any(k[0] in others for k in replies), "someone else's reply was claimed"
    assert {r.status for r in res.rows["public.messages"].values()} <= {"shared", "exclusive"}
    assert "shared" in {r.status for r in res.rows["public.messages"].values()}
    assert res.identifiers.get("aadhaar") and res.identifiers.get("pan"), "identifiers were not expanded from KYC"


def test_erasure_end_to_end(shop, tmp_path):
    uid, email = pick(shop, RICH)
    with psycopg.connect(shop) as c:
        replies_before = c.execute(
            "SELECT count(*) FROM review_replies rr JOIN reviews r ON r.id = rr.review_id "
            "WHERE r.author_id = %s AND rr.author_id <> %s", (uid, uid)).fetchone()[0]
        users_before = c.execute("SELECT count(*) FROM users").fetchone()[0]
    c_ = ctx()
    with db.connect(shop) as conn:
        a = analyze(conn, Config())
        p, _ = execute.make_plan(conn, a.catalog, a.findings, a.graph, Subject(email=email), c_)
    receipt = execute.apply(shop, p.to_dict(), Subject(email=email), c_, ledger_path=str(tmp_path / "l.jsonl"))

    assert receipt["residue_outside_kept_rows"] == 0 and not receipt["forced"]
    assert ledger.verify(tmp_path / "l.jsonl")[0]
    with psycopg.connect(shop) as c:
        row = c.execute("SELECT email, full_name, phone, pan FROM users WHERE id = %s", (uid,)).fetchone()
        assert row[0].endswith("@erased.invalid") and row[1] == "erased" and row[2] is None and row[3] is None
        assert c.execute("SELECT count(*) FROM users").fetchone()[0] == users_before  # tombstone, not delete
        assert c.execute(
            "SELECT count(*) FROM review_replies rr JOIN reviews r ON r.id = rr.review_id "
            "WHERE r.author_id = %s AND rr.author_id <> %s", (uid, uid)).fetchone()[0] == replies_before
        assert c.execute("SELECT count(*) FROM kyc_records WHERE user_id = %s", (uid,)).fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM support_tickets WHERE body ILIKE %s", (f"%{email}%",)).fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM messages WHERE body ILIKE %s", (f"%{email}%",)).fetchone()[0] == 0
        # Invoices are kept for GST and keep the buyer's name.
        kept = c.execute("SELECT buyer_name FROM invoices i JOIN orders o ON o.id = i.order_id WHERE o.buyer_id = %s",
                         (uid,)).fetchall()
        assert kept and all(name != "erased" for (name,) in kept)


def test_stale_plan_is_refused(shop):
    uid, email = pick(shop, RICH)
    c_ = ctx()
    with db.connect(shop) as conn:
        a = analyze(conn, Config())
        p, _ = execute.make_plan(conn, a.catalog, a.findings, a.graph, Subject(email=email), c_)
    with psycopg.connect(shop) as c:
        c.execute("INSERT INTO support_tickets (user_id, subject, body, created_at) VALUES (%s, 'x', %s, now())",
                  (uid, f"write to {email}"))
    with pytest.raises(execute.PlanMismatch):
        execute.apply(shop, p.to_dict(), Subject(email=email), c_)
    with psycopg.connect(shop) as c:
        assert c.execute("SELECT email FROM users WHERE id = %s", (uid,)).fetchone()[0] == email


def test_failed_verification_rolls_everything_back(shop, monkeypatch):
    uid, email = pick(shop, RICH)
    c_ = ctx()
    with db.connect(shop) as conn:
        a = analyze(conn, Config())
        p, _ = execute.make_plan(conn, a.catalog, a.findings, a.graph, Subject(email=email), c_)
    monkeypatch.setattr(execute, "residue", lambda *a, **k: {("public.users", (str(uid),)): {"email"}})
    with pytest.raises(execute.VerificationFailed):
        execute.apply(shop, p.to_dict(), Subject(email=email), c_)
    with psycopg.connect(shop) as c:
        assert c.execute("SELECT email FROM users WHERE id = %s", (uid,)).fetchone()[0] == email
        assert c.execute("SELECT count(*) FROM kyc_records WHERE user_id = %s", (uid,)).fetchone()[0] == 1


def test_cli_round_trip(shop, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("LOPA_KEY", "cd" * 32)
    # Someone with an order from the last year: rule 8(3) keeps that order, email included.
    _, email = pick(shop, RICH + " AND EXISTS (SELECT 1 FROM orders o2 WHERE o2.buyer_id = u.id AND o2.placed_at > '2025-12-20')")
    plan_file, ledger_file = str(tmp_path / "plan.json"), str(tmp_path / "ledger.jsonl")
    assert cli.main(["scan", shop]) == 0
    assert "orders.buyer_id" in capsys.readouterr().out
    assert cli.main(["find", shop, "--email", email]) == 0
    assert cli.main(["plan", shop, "--email", email, "--out", plan_file, "--today", TODAY.isoformat()]) == 0
    assert email not in open(plan_file, encoding="utf-8").read(), "plan file must not hold the identifier"
    assert cli.main(["erase", shop, "--plan", plan_file, "--email", email, "--yes", "--ledger", ledger_file,
                     "--today", TODAY.isoformat()]) == 0
    assert cli.main(["ledger", "verify", ledger_file]) == 0
    capsys.readouterr()
    assert cli.main(["verify", shop, "--email", email, "--today", TODAY.isoformat()]) == 0
    assert "kept by law" in capsys.readouterr().out


def test_composite_cascade_never_deletes_someone_elses_row(fresh_db):
    """A comment by user 2 hangs off user 1's project through a composite key
    with ON DELETE CASCADE. Erasing user 1 must keep the project as a
    tombstone, or the cascade would delete user 2's comment."""
    with psycopg.connect(fresh_db) as c:
        c.execute("""
            CREATE TABLE users (id bigint PRIMARY KEY, email text NOT NULL UNIQUE, full_name text NOT NULL);
            CREATE TABLE projects (owner_id bigint NOT NULL REFERENCES users(id), slug text NOT NULL,
                                   title text, created_at timestamptz NOT NULL DEFAULT now(),
                                   PRIMARY KEY (owner_id, slug));
            CREATE TABLE comments (id bigint PRIMARY KEY, author_id bigint NOT NULL REFERENCES users(id),
                                   project_owner bigint NOT NULL, project_slug text NOT NULL, body text NOT NULL,
                                   created_at timestamptz NOT NULL DEFAULT now(),
                                   FOREIGN KEY (project_owner, project_slug) REFERENCES projects ON DELETE CASCADE);
            INSERT INTO users VALUES (1, 'asha.rao@example.in', 'Asha Rao'), (2, 'vikram.s@example.in', 'Vikram S');
            INSERT INTO projects (owner_id, slug, title) VALUES (1, 'garden', 'Terrace garden');
            INSERT INTO comments (id, author_id, project_owner, project_slug, body) VALUES (10, 2, 1, 'garden', 'Lovely!');
        """)
    rules = policy.Rules.load()
    c_ = execute.Context(rules=rules, key=b"k" * 32, today=TODAY,
                         tables={"projects": {"class": "user_content"}, "comments": {"class": "user_content"}})
    subject = Subject(email="asha.rao@example.in")
    with db.connect(fresh_db) as conn:
        a = analyze(conn, Config())
        p, _ = execute.make_plan(conn, a.catalog, a.findings, a.graph, subject, c_)
    projects = [d for d in p.decisions if d.table == "public.projects"]
    assert projects and projects[0].action == "scrub", "the project must become a tombstone"
    execute.apply(fresh_db, p.to_dict(), subject, c_)
    with psycopg.connect(fresh_db) as c:
        assert c.execute("SELECT body FROM comments WHERE id = 10").fetchone() == ("Lovely!",)
        assert c.execute("SELECT count(*) FROM projects").fetchone()[0] == 1
