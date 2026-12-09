import json

import pytest

from lopa import detect, ids
from lopa.db import Column, Table


def col(name, typ="text", nullable=True):
    return Column(name, typ, nullable, typ in ("text", "character varying"), typ in ("json", "jsonb"))


@pytest.mark.parametrize("name,kind", [
    ("email", "email"), ("customer_email", "email"), ("billingPhone", "in_mobile"),
    ("pan_no", "pan"), ("aadhaar_number", "aadhaar"), ("encrypted_password", "credential"),
    ("last_login_ip", "ip_address"), ("buyer_name", "name"), ("shipping_address_line1", "address"),
    ("pin_code", "pincode"), ("date_of_birth", "dob"), ("upi_id", "upi"), ("token", "credential"),
])
def test_name_rules(name, kind):
    assert detect.name_kind(name) == kind


@pytest.mark.parametrize("name", ["email_verified", "phone_count", "is_email_public", "password_changed_at", "status", "product_name"])
def test_names_that_describe_but_do_not_hold(name):
    assert detect.name_kind(name) is None


def test_bare_name_counts_only_in_person_tables():
    users, products = Table("public.users"), Table("public.products")
    assert detect.classify_column(users, col("name"), []).kind == "name"
    assert detect.classify_column(products, col("name"), ["Kurta"]) is None


def test_values_beat_names_and_checksums_matter():
    t = Table("public.orders")
    body = "23456789012"
    aadhaar = [body[:-1] + str(i) + ids.verhoeff_digit(body[:-1] + str(i)) for i in range(10)]
    f = detect.classify_column(t, col("ref"), aadhaar)
    assert f.kind == "aadhaar" and f.source == "value" and f.confidence >= 0.95
    # Same shape, wrong check digits: an order number column is not Aadhaar.
    orders = [a[:-1] + str((int(a[-1]) + 1) % 10) for a in aadhaar]
    assert detect.classify_column(t, col("ref"), orders) is None


def test_contradicting_values_drop_a_name_hint():
    t = Table("public.kitchen")
    assert detect.classify_column(t, col("pan"), ["frying pan", "tawa"]) is None


def test_name_hint_survives_on_an_empty_column():
    f = detect.classify_column(Table("public.users"), col("aadhaar"), [None, None])
    assert f.kind == "aadhaar" and f.source == "name" and f.confidence == 0.6


def test_type_mismatch_blocks_name_hint():
    assert detect.classify_column(Table("public.users"), col("email", "boolean"), ["true"]) is None


def test_identifiers_inside_json_are_found():
    t = Table("public.notifications")
    payload = [json.dumps({"to": "ravi.k@gmail.com", "n": 1}), json.dumps({"template": "x"})]
    f = detect.classify_column(t, col("payload", "jsonb"), payload)
    assert f.kind == "free_text:email" and f.source == "embedded" and f.match_rate == 0.5


def test_mask_never_returns_the_value():
    assert detect.mask("ravi.k@gmail.com") == "r***@gmail.com"
    assert detect.mask("9876543210") == "98******10"
