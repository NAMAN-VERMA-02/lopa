"""Validators for identifiers that show up in Indian databases.

Each validator takes one string and returns True only when the value has the
right shape *and* passes the checksum where the identifier has one. Checksums
matter: a 12-digit order number looks like an Aadhaar number, but only about
one random 12-digit string in ten passes Verhoeff.
"""

from __future__ import annotations

import ipaddress
import re

# Verhoeff tables (dihedral group D5), used by UIDAI for the Aadhaar check digit.
_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)
_INV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def verhoeff_ok(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def verhoeff_digit(digits: str) -> str:
    """Check digit to append to `digits` so the result passes Verhoeff."""
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[(i + 1) % 8][int(ch)]]
    return str(_INV[c])


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


_SEP = re.compile(r"[\s\-]")


def _compact(value: str) -> str:
    return _SEP.sub("", value.strip())


def aadhaar(value: str) -> bool:
    # UIDAI never issues numbers starting with 0 or 1.
    v = _compact(value)
    return len(v) == 12 and v.isdigit() and v[0] not in "01" and verhoeff_ok(v)


_MASKED_AADHAAR = re.compile(r"^[Xx*]{4}\s?[Xx*]{4}\s?\d{4}$")


def masked_aadhaar(value: str) -> bool:
    return bool(_MASKED_AADHAAR.match(value.strip()))


# 4th character of a PAN is the holder type. Only "P" is an individual; a
# company PAN ("C") is not personal data under the DPDP Act.
PAN_HOLDER_TYPES = {
    "P": "individual",
    "C": "company",
    "H": "hindu undivided family",
    "F": "firm or llp",
    "A": "association of persons",
    "T": "trust",
    "B": "body of individuals",
    "L": "local authority",
    "J": "artificial juridical person",
    "G": "government",
}
_PAN = re.compile(r"^[A-Z]{3}[ABCFGHLJPT][A-Z]\d{4}[A-Z]$")


def pan(value: str) -> bool:
    return bool(_PAN.match(value.strip().upper()))


def pan_is_individual(value: str) -> bool:
    v = value.strip().upper()
    return pan(v) and v[3] == "P"


_GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_GST_STATES = {f"{n:02d}" for n in range(1, 39)} | {"97", "99"}


def gstin_check_char(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        product = _GST_CHARS.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return _GST_CHARS[(36 - total % 36) % 36]


def gstin(value: str) -> bool:
    v = value.strip().upper()
    if len(v) != 15 or v[:2] not in _GST_STATES or not pan(v[2:12]) or v[13] != "Z":
        return False
    if any(ch not in _GST_CHARS for ch in v):
        return False
    return gstin_check_char(v[:14]) == v[14]


_IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")


def ifsc(value: str) -> bool:
    return bool(_IFSC.match(value.strip().upper()))


# A UPI address is handle@provider; unlike an email the provider has no dot.
_UPI = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-_]{1,255}@[A-Za-z][A-Za-z0-9]{1,63}$")


def upi(value: str) -> bool:
    return bool(_UPI.match(value.strip()))


_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")


def email(value: str) -> bool:
    v = value.strip()
    return len(v) <= 254 and bool(_EMAIL.match(v))


def normalize_mobile(value: str) -> str | None:
    """Return the 10-digit national number for an Indian mobile, else None."""
    v = re.sub(r"[\s\-()]", "", value.strip())
    if v.startswith("+91"):
        v = v[3:]
    elif v.startswith("0091"):
        v = v[4:]
    elif len(v) == 12 and v.startswith("91"):
        v = v[2:]
    elif len(v) == 11 and v.startswith("0"):
        v = v[1:]
    if len(v) == 10 and v.isdigit() and v[0] in "6789":
        return v
    return None


def in_mobile(value: str) -> bool:
    return normalize_mobile(value) is not None


_PINCODE = re.compile(r"^[1-9]\d{2}\s?\d{3}$")


def pincode(value: str) -> bool:
    return bool(_PINCODE.match(value.strip()))


_EPIC = re.compile(r"^[A-Z]{3}\d{7}$")


def voter_id(value: str) -> bool:
    return bool(_EPIC.match(value.strip().upper()))


_PASSPORT = re.compile(r"^[A-PR-WY][1-9]\d\s?\d{4}[1-9]$")


def passport(value: str) -> bool:
    return bool(_PASSPORT.match(value.strip().upper()))


_STATE_CODES = (
    "AN AP AR AS BR CH CG DD DL DN GA GJ HR HP JK JH KA KL LA LD MP MH MN ML MZ "
    "NL OD OR PY PB RJ SK TN TS TR UP UK UA WB"
).split()
_VEHICLE = re.compile(r"^(" + "|".join(_STATE_CODES) + r")\d{1,2}[A-Z]{0,3}\d{4}$")
_VEHICLE_BH = re.compile(r"^\d{2}BH\d{4}[A-Z]{1,2}$")


def vehicle_reg(value: str) -> bool:
    v = re.sub(r"[\s\-]", "", value.strip().upper())
    return bool(_VEHICLE.match(v) or _VEHICLE_BH.match(v))


def card_number(value: str) -> bool:
    v = _compact(value)
    return 13 <= len(v) <= 19 and v.isdigit() and luhn_ok(v)


def ip_address(value: str) -> bool:
    try:
        ipaddress.ip_address(value.strip())
    except ValueError:
        return False
    return True


# Order matters: checksum validators first, so a value that passes Verhoeff is
# reported as Aadhaar before the weaker shape-only checks get a look.
VALIDATORS = {
    "aadhaar": aadhaar,
    "gstin": gstin,
    "card_number": card_number,
    "pan": pan,
    "email": email,
    "upi": upi,
    "in_mobile": in_mobile,
    "ifsc": ifsc,
    "voter_id": voter_id,
    "passport": passport,
    "vehicle_reg": vehicle_reg,
    "masked_aadhaar": masked_aadhaar,
    "ip_address": ip_address,
    "pincode": pincode,
}

# Validators with a checksum or a format strict enough to trust from values alone.
STRONG = {"aadhaar", "gstin", "card_number", "pan", "email", "upi", "ifsc", "masked_aadhaar"}


def identify(value: str) -> str | None:
    """Name of the first validator that accepts `value`, or None."""
    for kind, check in VALIDATORS.items():
        if check(value):
            return kind
    return None


# Patterns for finding identifiers inside free text and JSON. Each candidate
# is confirmed with the validator above before it counts.
TEXT_PATTERNS = {
    "email": re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}"),
    "aadhaar": re.compile(r"(?<!\w)[2-9]\d{3}[\s\-]?\d{4}[\s\-]?\d{4}(?!\w)"),
    "pan": re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}\d{4}[A-Z](?![A-Za-z0-9])"),
    "gstin": re.compile(r"(?<![A-Za-z0-9])\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z](?![A-Za-z0-9])"),
    "in_mobile": re.compile(r"(?<![\w+])(?:\+91[\s\-]?|0)?[6-9]\d{4}[\s\-]?\d{5}(?!\w)"),
    "upi": re.compile(r"(?<![A-Za-z0-9.\-_])[A-Za-z0-9][A-Za-z0-9.\-_]{1,255}@[A-Za-z][A-Za-z0-9]{1,63}(?![A-Za-z0-9.])"),
}


def find_in_text(text: str) -> list[tuple[str, str]]:
    """All (kind, value) identifiers found in free text, checksum-confirmed."""
    hits = []
    for kind, pattern in TEXT_PATTERNS.items():
        for m in pattern.finditer(text):
            if VALIDATORS[kind](m.group(0)):
                hits.append((kind, m.group(0)))
    return hits
