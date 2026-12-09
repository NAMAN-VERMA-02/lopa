import psycopg
import pytest

from lopa.resolve import prefilter, text_pattern

NEEDLES = {"email": {"a.b+c@gmail.com"}, "in_mobile": {"9876543210"}, "pan": {"ABCPE1234F"},
           "aadhaar": {"234567890124"}}


@pytest.mark.parametrize("text,hit", [
    ("mail A.B+C@GMAIL.COM now", True),       # case folds; dots and plus are literal
    ("aXb+c@gmail.com", False),               # a dot must not match any character
    ("call +91 98765-43210", True),
    ("call (0)98765.43210", True),
    ("call +91 9876 543 210", True),          # 4-3-3 grouping splits the last four digits
    ("ref 98765432101", False),               # extra digit: a different number
    ('{"phone": 9876543210}', True),
    ("aadhaar 2345 6789 0124", True),
    ("pan abcpe1234f", True),
])
def test_text_pattern_in_postgres(pg_admin, text, hit):
    with psycopg.connect(pg_admin) as c:
        like = c.execute('SELECT %s COLLATE "C" ILIKE ANY(%s)', (text, prefilter(NEEDLES))).fetchone()[0]
        regex = c.execute('SELECT %s COLLATE "C" ~* %s', (text, text_pattern(NEEDLES))).fetchone()[0]
    assert regex is hit
    if hit:
        assert like, "the prefilter must never drop a real match"
