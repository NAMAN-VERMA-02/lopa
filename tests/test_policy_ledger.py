from datetime import date

import pytest

from lopa import ledger, policy


def test_add_period_clamps_month_ends():
    assert policy.add_period(date(2024, 1, 31), "P1M") == date(2024, 2, 29)
    assert policy.add_period(date(2023, 1, 31), "P1M") == date(2023, 2, 28)
    assert policy.add_period(date(2024, 2, 29), "P1Y") == date(2025, 2, 28)
    assert policy.add_period(date(2026, 1, 1), "P180D") == date(2026, 6, 30)
    assert policy.add_period(date(2020, 12, 31), "P72M") == date(2026, 12, 31)


def test_indian_financial_year_and_gst_due_date():
    assert policy.fy_end(date(2025, 3, 31)) == date(2025, 3, 31)
    assert policy.fy_end(date(2025, 4, 1)) == date(2026, 3, 31)
    assert policy.gst_annual_return_due(date(2025, 6, 1)) == date(2026, 12, 31)


def test_rules_file_loads_and_cites_sources():
    rules = policy.Rules.load()
    assert {o.id for o in rules.obligations} >= {"dpdp-s12-3", "dpdp-rule-8-3", "cgst-s36", "cert-in-2022-logs"}
    for o in rules.obligations:
        assert o.source.startswith("https://") and o.law and o.provision
    assert rules.meta["reviewed_by"] == ""  # nobody has reviewed it as a lawyer; do not pretend otherwise


def test_profile_decides_which_laws_apply():
    rules = policy.Rules.load()
    rbi = rules.by_id("rbi-kyc-md-s46")
    assert not policy.Profile().matches(rbi.when)
    assert policy.Profile(regulators=["rbi"]).matches(rbi.when)
    assert not policy.Profile(entity="llp").matches(rules.by_id("companies-act-s128-5").when)


def _row(table, status="exclusive"):
    from lopa.resolve import RowRef
    return RowRef(f"public.{table}", ("1",), ("id",), status, "test")


def test_staged_retention_on_an_order():
    rules = policy.Rules.load()
    pii = {"customer_email": "contact", "shipping_address": "location"}
    d = policy._decide_row(_row("orders"), "transaction", date(2026, 6, 1), pii, rules, policy.Profile(), date(2026, 12, 9))
    assert d.action == "retain" and d.scrub_columns == []  # rule 8(3) keeps everything for a year
    assert d.next_review == date(2027, 6, 1) and d.next_scrub == ["customer_email"]
    later = policy._decide_row(_row("orders"), "transaction", date(2024, 6, 1), pii, rules, policy.Profile(), date(2026, 12, 9))
    assert later.action == "retain" and later.scrub_columns == ["customer_email"]  # only the Companies Act is left


def test_expired_rows_are_erased_and_unknown_tables_reviewed():
    rules = policy.Rules.load()
    old_log = policy._decide_row(_row("audit_log"), "processing_log", date(2024, 1, 1), {}, rules, policy.Profile(), date(2026, 12, 9))
    assert old_log.action == "delete"
    unknown = policy._decide_row(_row("mystery"), None, None, {}, rules, policy.Profile(), date(2026, 12, 9))
    assert unknown.action == "review"
    shared = policy._decide_row(_row("messages", "shared"), "user_content", None, {}, rules, policy.Profile(), date(2026, 12, 9))
    assert shared.action == "keep_for_other"


def test_broad_rule_8_3_keeps_everything_for_a_year():
    rules = policy.Rules.load()
    recent = date(2026, 10, 1)
    narrow = policy._decide_row(_row("reviews"), "user_content", recent, {}, rules, policy.Profile(), date(2026, 12, 9))
    broad = policy._decide_row(_row("reviews"), "user_content", recent, {}, rules, policy.Profile(rule_8_3_scope="broad"), date(2026, 12, 9))
    assert narrow.action == "delete" and broad.action == "retain"


def test_ledger_chain_detects_edits_and_removals(tmp_path):
    path = tmp_path / "ledger.jsonl"
    for i in range(3):
        ledger.append(path, {"type": "erasure", "n": i})
    assert ledger.verify(path) == (True, 3, "")
    lines = path.read_text().splitlines()
    path.write_text("\n".join([lines[0], lines[1].replace('"n": 1', '"n": 9'), lines[2]]) + "\n")
    ok, at, problem = ledger.verify(path)
    assert not ok and at == 2 and "edited" in problem
    path.write_text("\n".join([lines[0], lines[2]]) + "\n")
    ok, at, problem = ledger.verify(path)
    assert not ok and at == 2 and "removed" in problem


def test_ledger_key_from_env(monkeypatch):
    monkeypatch.setenv("LOPA_KEY", "ab" * 32)
    assert ledger.load_key() == bytes.fromhex("ab" * 32)


@pytest.mark.parametrize("bad", ["1Y", "P1W", "P"])
def test_bad_periods_are_rejected(bad):
    with pytest.raises(ValueError):
        policy.add_period(date(2026, 1, 1), bad)
