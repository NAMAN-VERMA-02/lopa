import random

import pytest

from lopa import ids


def test_verhoeff_textbook_example():
    assert ids.verhoeff_digit("236") == "3"
    assert ids.verhoeff_ok("2363")
    assert not ids.verhoeff_ok("2364")


def test_aadhaar_needs_checksum_and_valid_first_digit():
    rng = random.Random(1)
    for _ in range(200):
        body = str(rng.randint(2, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(10))
        good = body + ids.verhoeff_digit(body)
        assert ids.aadhaar(good)
        assert ids.aadhaar(f"{good[:4]} {good[4:8]} {good[8:]}")
        bad = good[:-1] + str((int(good[-1]) + 1) % 10)
        assert not ids.aadhaar(bad)
    zero = "0" + "1234567890"
    assert not ids.aadhaar(zero + ids.verhoeff_digit(zero))


def test_random_12_digit_numbers_rarely_pass_as_aadhaar():
    rng = random.Random(2)
    hits = sum(ids.aadhaar(str(rng.randint(2 * 10**11, 10**12 - 1))) for _ in range(5000))
    assert 0.07 < hits / 5000 < 0.13  # Verhoeff accepts about 1 in 10 random strings


def test_pan_holder_type():
    assert ids.pan("ABCPE1234F") and ids.pan_is_individual("abcpe1234f")
    assert ids.pan("AAACR5055K") and not ids.pan_is_individual("AAACR5055K")
    assert not ids.pan("ABCXE1234F")  # X is not a holder type
    assert not ids.pan("ABCPE12345")


def test_gstin_published_example_and_mutation():
    assert ids.gstin_check_char("27AAPFU0939F1Z") == "V"
    assert ids.gstin("27AAPFU0939F1ZV")
    assert not ids.gstin("27AAPFU0939F1ZW")
    assert not ids.gstin("40AAPFU0939F1ZV")  # no state 40


@pytest.mark.parametrize("raw", ["9876543210", "+91 98765 43210", "+91-98765-43210", "09876543210", "919876543210", "0091 9876543210"])
def test_mobile_formats(raw):
    assert ids.normalize_mobile(raw) == "9876543210"


@pytest.mark.parametrize("raw", ["5876543210", "98765432", "91.234.123.45", "1234567890"])
def test_not_mobile(raw):
    assert not ids.in_mobile(raw)


def test_upi_is_not_email():
    assert ids.upi("ravi.kumar@okaxis") and not ids.email("ravi.kumar@okaxis")
    assert ids.email("ravi.kumar@gmail.com") and not ids.upi("ravi.kumar@gmail.com")


def test_identify_prefers_checksummed_kinds():
    body = "23456789012"
    assert ids.identify(body + ids.verhoeff_digit(body)) == "aadhaar"
    assert ids.identify("4111 1111 1111 1111") == "card_number"
    assert ids.identify("10.0.0.1") == "ip_address"


def test_find_in_text_confirms_with_validators():
    body = "23456789012"
    aad = body + ids.verhoeff_digit(body)
    text = f"mail ravi.k@gmail.com, call +91 98765 43210, upi ravi@ybl, PAN ABCPE1234F, aadhaar {aad[:4]} {aad[4:8]} {aad[8:]}"
    kinds = {k for k, _ in ids.find_in_text(text)}
    assert kinds == {"email", "in_mobile", "upi", "pan", "aadhaar"}


def test_hex_tokens_and_order_numbers_are_not_identifiers():
    assert ids.find_in_text("token ab7512345608cd99e1") == []
    assert ids.find_in_text("order INV/2026/0000123") == []
