"""`dukaan`: a demo marketplace database with the traps real apps have.

Every trap here was seen in real schemas:
  * orders.buyer_id and reviews.author_id point at users with no FOREIGN KEY
  * notifications uses a Rails-style polymorphic pair (recipient_type/recipient_id)
  * orders keeps a copy of the buyer's email and a JSON copy of the address
  * review_replies has ON DELETE CASCADE, so deleting a review deletes other
    people's replies
  * messages and follows belong to two people at once
  * invoices, KYC records and audit logs must be kept for years by law
  * wishlists has no primary key
The generator is deterministic for a given seed, so tests and benchmarks are
repeatable.
"""

from __future__ import annotations

import io
import json
import random
from datetime import date, datetime, timedelta, timezone

import psycopg
import psycopg.conninfo

from . import ids

SCHEMA = """
CREATE TABLE users (
    id bigserial PRIMARY KEY,
    full_name text NOT NULL,
    email text NOT NULL UNIQUE,
    phone text,
    pan text,
    dob date,
    gender text,
    encrypted_password text NOT NULL,
    last_login_ip text,
    created_at timestamptz NOT NULL
);
CREATE TABLE addresses (
    id bigserial PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    line1 text NOT NULL,
    city text NOT NULL,
    state text NOT NULL,
    pincode text NOT NULL,
    phone text,
    created_at timestamptz NOT NULL
);
CREATE TABLE kyc_records (
    id bigserial PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users(id),
    pan text NOT NULL,
    aadhaar text,
    document_url text,
    verified_at timestamptz,
    created_at timestamptz NOT NULL
);
CREATE TABLE sellers (
    id bigserial PRIMARY KEY,
    user_id bigint REFERENCES users(id),
    business_name text NOT NULL,
    gstin text,
    bank_account_no text,
    ifsc text,
    upi_id text,
    created_at timestamptz NOT NULL
);
CREATE TABLE products (
    id bigserial PRIMARY KEY,
    seller_id bigint NOT NULL REFERENCES sellers(id),
    name text NOT NULL,
    price_paise bigint NOT NULL
);
CREATE TABLE orders (
    id bigserial PRIMARY KEY,
    buyer_id bigint NOT NULL,
    seller_id bigint NOT NULL REFERENCES sellers(id),
    status text NOT NULL,
    total_paise bigint NOT NULL,
    customer_email text,
    shipping_address jsonb,
    placed_at timestamptz NOT NULL
);
CREATE INDEX orders_buyer_id_idx ON orders(buyer_id);
CREATE TABLE order_items (
    id bigserial PRIMARY KEY,
    order_id bigint NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id bigint NOT NULL REFERENCES products(id),
    qty int NOT NULL,
    price_paise bigint NOT NULL
);
CREATE TABLE invoices (
    id bigserial PRIMARY KEY,
    order_id bigint NOT NULL UNIQUE REFERENCES orders(id),
    invoice_no text NOT NULL UNIQUE,
    buyer_name text NOT NULL,
    buyer_address text,
    buyer_state text NOT NULL,
    buyer_gstin text,
    amount_paise bigint NOT NULL,
    issued_at timestamptz NOT NULL
);
CREATE TABLE payments (
    id bigserial PRIMARY KEY,
    order_id bigint NOT NULL REFERENCES orders(id),
    method text NOT NULL,
    upi_vpa text,
    card_last4 text,
    amount_paise bigint NOT NULL,
    paid_at timestamptz NOT NULL
);
CREATE TABLE reviews (
    id bigserial PRIMARY KEY,
    product_id bigint NOT NULL REFERENCES products(id),
    author_id bigint NOT NULL,
    rating int NOT NULL,
    body text,
    created_at timestamptz NOT NULL
);
CREATE INDEX reviews_author_id_idx ON reviews(author_id);
CREATE TABLE review_replies (
    id bigserial PRIMARY KEY,
    review_id bigint NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    author_id bigint NOT NULL REFERENCES users(id),
    body text NOT NULL,
    created_at timestamptz NOT NULL
);
CREATE TABLE messages (
    id bigserial PRIMARY KEY,
    sender_id bigint NOT NULL REFERENCES users(id),
    recipient_id bigint NOT NULL REFERENCES users(id),
    body text NOT NULL,
    sent_at timestamptz NOT NULL
);
CREATE TABLE follows (
    follower_id bigint NOT NULL REFERENCES users(id),
    followed_id bigint NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL,
    PRIMARY KEY (follower_id, followed_id)
);
CREATE TABLE support_tickets (
    id bigserial PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users(id),
    subject text NOT NULL,
    body text NOT NULL,
    created_at timestamptz NOT NULL
);
CREATE TABLE notifications (
    id bigserial PRIMARY KEY,
    recipient_type text NOT NULL,
    recipient_id bigint NOT NULL,
    kind text NOT NULL,
    payload jsonb,
    created_at timestamptz NOT NULL
);
CREATE TABLE audit_log (
    id bigserial PRIMARY KEY,
    actor_id bigint,
    action text NOT NULL,
    ip text,
    user_agent text,
    created_at timestamptz NOT NULL
);
CREATE TABLE sessions (
    id bigserial PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token text NOT NULL,
    ip text,
    created_at timestamptz NOT NULL
);
CREATE TABLE referrals (
    id bigserial PRIMARY KEY,
    referrer_id bigint NOT NULL REFERENCES users(id),
    referred_email text NOT NULL,
    created_at timestamptz NOT NULL
);
CREATE TABLE wishlists (
    user_id bigint NOT NULL REFERENCES users(id),
    product_id bigint NOT NULL REFERENCES products(id),
    created_at timestamptz NOT NULL
);
"""

TABLES = [
    "users", "addresses", "kyc_records", "sellers", "products", "orders", "order_items", "invoices",
    "payments", "reviews", "review_replies", "messages", "follows", "support_tickets", "notifications",
    "audit_log", "sessions", "referrals", "wishlists",
]

FIRST = (
    "Aarav Vivaan Aditya Vihaan Arjun Sai Reyansh Ayaan Krishna Ishaan Shaurya Atharv Kabir Rohan Dhruv "
    "Ananya Diya Saanvi Aadhya Pari Anika Navya Myra Sara Ira Kavya Meera Riya Tanvi Nisha Priya Pooja "
    "Mohammed Imran Farhan Zoya Ayesha Gurpreet Harleen Jaspreet Lalit Venkat Lakshmi Murugan Deepa Anil"
).split()
LAST = (
    "Sharma Verma Gupta Singh Kumar Patel Shah Reddy Rao Nair Iyer Menon Das Bose Chatterjee Banerjee "
    "Mukherjee Joshi Kulkarni Deshpande Pillai Khan Ansari Qureshi Gill Sandhu Yadav Mishra Tiwari Pandey"
).split()
PLACES = [
    ("Ghaziabad", "Uttar Pradesh", "09", "201"), ("Noida", "Uttar Pradesh", "09", "201"),
    ("Lucknow", "Uttar Pradesh", "09", "226"), ("New Delhi", "Delhi", "07", "110"),
    ("Gurugram", "Haryana", "06", "122"), ("Jaipur", "Rajasthan", "08", "302"),
    ("Mumbai", "Maharashtra", "27", "400"), ("Pune", "Maharashtra", "27", "411"),
    ("Bengaluru", "Karnataka", "29", "560"), ("Chennai", "Tamil Nadu", "33", "600"),
    ("Hyderabad", "Telangana", "36", "500"), ("Kolkata", "West Bengal", "19", "700"),
    ("Kochi", "Kerala", "32", "682"), ("Ahmedabad", "Gujarat", "24", "380"),
]
STREETS = "MG Road|Station Road|Gandhi Nagar|Civil Lines|Sector 62|Raj Nagar Extension|Indiranagar|Anna Nagar|Salt Lake|Banjara Hills".split("|")
UPI_HANDLES = ["okaxis", "oksbi", "okhdfcbank", "okicici", "ybl", "paytm", "ibl", "axl"]
PRODUCTS = "Kurta|Saree|Pressure Cooker|Tea Masala|Phone Cover|School Bag|LED Bulb|Steel Tiffin|Cricket Bat|Notebook Pack".split("|")
AGENTS = ["Mozilla/5.0 (Linux; Android 14)", "Mozilla/5.0 (Windows NT 10.0)", "okhttp/4.12.0"]

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def fake_aadhaar(rng: random.Random) -> str:
    body = str(rng.randint(2, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(10))
    return body + ids.verhoeff_digit(body)


def fake_pan(rng: random.Random, surname: str, holder: str = "P") -> str:
    letters = "".join(rng.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ") for _ in range(3))
    return f"{letters}{holder}{surname[0].upper()}{rng.randint(0, 9999):04d}{rng.choice('ABCDEFGHIJKLMNOPQRSTUVWXYZ')}"


def fake_gstin(rng: random.Random, state_code: str, pan: str) -> str:
    first14 = f"{state_code}{pan}{rng.choice('123456789')}Z"
    return first14 + ids.gstin_check_char(first14)


def fake_mobile(rng: random.Random) -> str:
    return str(rng.choice("6789")) + "".join(str(rng.randint(0, 9)) for _ in range(9))


def _ts(rng: random.Random, start: datetime, end: datetime = NOW) -> datetime:
    span = max(1, int((end - start).total_seconds()))
    return start + timedelta(seconds=rng.randint(0, span))


class _Copy:
    """Buffers rows per table and writes them with COPY, which is ~50x faster than INSERT."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[list[str], list[list]]] = {}

    def add(self, table: str, columns: list[str], row: list) -> None:
        self.rows.setdefault(table, (columns, []))[1].append(row)

    def flush(self, conn: psycopg.Connection) -> None:
        for table in TABLES:
            if table not in self.rows:
                continue
            columns, rows = self.rows[table]
            with conn.cursor().copy(f"COPY {table} ({', '.join(columns)}) FROM STDIN") as cp:
                for row in rows:
                    cp.write_row(row)


def generate(conn: psycopg.Connection, users: int = 2000, seed: int = 7) -> dict:
    """Create the schema and fill it. Returns counts per table."""
    rng = random.Random(seed)
    conn.execute(SCHEMA)
    out = _Copy()
    people = []
    used_emails: set[str] = set()
    for uid in range(1, users + 1):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        city, state, scode, pin3 = rng.choice(PLACES)
        base = f"{first}.{last}".lower()
        email = f"{base}{uid}@{rng.choice(['gmail.com', 'yahoo.co.in', 'outlook.com', 'rediffmail.com'])}"
        used_emails.add(email)
        phone = fake_mobile(rng)
        pan = fake_pan(rng, last)
        created = _ts(rng, datetime(2019, 1, 1, tzinfo=timezone.utc))
        people.append(dict(id=uid, first=first, last=last, email=email, phone=phone, pan=pan,
                           city=city, state=state, scode=scode, pin3=pin3, created=created))
        dob = date(rng.randint(1960, 2005), rng.randint(1, 12), rng.randint(1, 28))
        out.add("users", ["id", "full_name", "email", "phone", "pan", "dob", "gender", "encrypted_password",
                          "last_login_ip", "created_at"],
                [uid, f"{first} {last}", email, rng.choice([phone, "+91 " + phone, "0" + phone]), pan, dob,
                 rng.choice(["female", "male", None]), "$2a$12$" + "".join(rng.choice("abcdef0123456789") for _ in range(53)),
                 f"{rng.randint(1, 223)}.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}", created])

    addr_id = kyc_id = 0
    for p in people:
        for _ in range(rng.choice([1, 1, 2])):
            addr_id += 1
            p.setdefault("addresses", []).append(addr_id)
            line1 = f"{rng.randint(1, 400)}, {rng.choice(STREETS)}"
            p["line1"] = line1
            p["pincode"] = f"{p['pin3']}{rng.randint(1, 99):03d}"
            out.add("addresses", ["id", "user_id", "line1", "city", "state", "pincode", "phone", "created_at"],
                    [addr_id, p["id"], line1, p["city"], p["state"], p["pincode"], p["phone"], p["created"]])
        if rng.random() < 0.35:
            kyc_id += 1
            p["aadhaar"] = fake_aadhaar(rng)
            out.add("kyc_records", ["id", "user_id", "pan", "aadhaar", "document_url", "verified_at", "created_at"],
                    [kyc_id, p["id"], p["pan"], p["aadhaar"], f"s3://kyc-docs/{p['id']}/aadhaar.jpg",
                     _ts(rng, p["created"]), p["created"]])

    seller_ids = []
    for sid in range(1, max(2, users // 20) + 1):
        owner = rng.choice(people) if rng.random() < 0.6 else None
        city, state, scode, _ = rng.choice(PLACES)
        biz_pan = fake_pan(rng, "Traders", holder=rng.choice("PCF"))
        out.add("sellers", ["id", "user_id", "business_name", "gstin", "bank_account_no", "ifsc", "upi_id", "created_at"],
                [sid, owner["id"] if owner else None, f"{rng.choice(LAST)} {rng.choice(['Traders', 'Stores', 'Enterprises'])}",
                 fake_gstin(rng, scode, biz_pan), "".join(str(rng.randint(0, 9)) for _ in range(rng.randint(11, 16))),
                 f"{rng.choice(['SBIN', 'HDFC', 'ICIC', 'PUNB', 'UTIB'])}0{rng.randint(0, 999999):06d}",
                 f"{rng.choice(LAST).lower()}{sid}@{rng.choice(UPI_HANDLES)}", _ts(rng, datetime(2019, 1, 1, tzinfo=timezone.utc))])
        seller_ids.append(sid)

    product_id = 0
    products = []
    for sid in seller_ids:
        for _ in range(rng.randint(3, 8)):
            product_id += 1
            products.append(product_id)
            out.add("products", ["id", "seller_id", "name", "price_paise"],
                    [product_id, sid, rng.choice(PRODUCTS), rng.randint(99, 9999) * 100])

    order_id = item_id = invoice_id = payment_id = 0
    for p in people:
        for _ in range(rng.choice([0, 1, 1, 2, 3])):
            order_id += 1
            placed = _ts(rng, p["created"])
            seller = rng.choice(seller_ids)
            total = 0
            for _ in range(rng.randint(1, 3)):
                item_id += 1
                price = rng.randint(99, 4999) * 100
                total += price
                out.add("order_items", ["id", "order_id", "product_id", "qty", "price_paise"],
                        [item_id, order_id, rng.choice(products), 1, price])
            ship = {"name": f"{p['first']} {p['last']}", "phone": p["phone"], "line1": p.get("line1", ""),
                    "city": p["city"], "pincode": p.get("pincode", "")}
            out.add("orders", ["id", "buyer_id", "seller_id", "status", "total_paise", "customer_email",
                               "shipping_address", "placed_at"],
                    [order_id, p["id"], seller, rng.choice(["delivered", "delivered", "cancelled", "shipped"]), total,
                     p["email"], json.dumps(ship), placed])
            invoice_id += 1
            out.add("invoices", ["id", "order_id", "invoice_no", "buyer_name", "buyer_address", "buyer_state",
                                 "buyer_gstin", "amount_paise", "issued_at"],
                    [invoice_id, order_id, f"INV/{placed.year}/{invoice_id:07d}", f"{p['first']} {p['last']}",
                     f"{p.get('line1', '')}, {p['city']} {p.get('pincode', '')}", p["state"], None, total, placed])
            payment_id += 1
            method = rng.choice(["upi", "upi", "card", "cod"])
            out.add("payments", ["id", "order_id", "method", "upi_vpa", "card_last4", "amount_paise", "paid_at"],
                    [payment_id, order_id, method,
                     f"{p['first'].lower()}{p['id']}@{rng.choice(UPI_HANDLES)}" if method == "upi" else None,
                     f"{rng.randint(0, 9999):04d}" if method == "card" else None, total, placed])

    review_id = reply_id = 0
    for p in people:
        for _ in range(rng.choice([0, 0, 1, 2])):
            review_id += 1
            body = rng.choice(["Good quality, fast delivery.", "Not as described.", "Value for money!",
                               f"Seller did not respond, call me on {p['phone']}"])
            out.add("reviews", ["id", "product_id", "author_id", "rating", "body", "created_at"],
                    [review_id, rng.choice(products), p["id"], rng.randint(1, 5), body, _ts(rng, p["created"])])
            if rng.random() < 0.5:
                other = rng.choice(people)
                if other["id"] != p["id"]:
                    reply_id += 1
                    out.add("review_replies", ["id", "review_id", "author_id", "body", "created_at"],
                            [reply_id, review_id, other["id"], "Same experience here.", _ts(rng, p["created"])])

    msg_id = 0
    follows: set[tuple[int, int]] = set()
    for p in people:
        for _ in range(rng.choice([0, 1, 2])):
            other = rng.choice(people)
            if other["id"] == p["id"]:
                continue
            msg_id += 1
            out.add("messages", ["id", "sender_id", "recipient_id", "body", "sent_at"],
                    [msg_id, p["id"], other["id"], rng.choice(["Is this available?", "Thanks!",
                     f"Send to {p['email']}"]), _ts(rng, p["created"])])
            if (p["id"], other["id"]) not in follows:
                follows.add((p["id"], other["id"]))
                out.add("follows", ["follower_id", "followed_id", "created_at"], [p["id"], other["id"], _ts(rng, p["created"])])

    ticket_id = notif_id = log_id = session_id = referral_id = 0
    for p in people:
        if rng.random() < 0.2:
            ticket_id += 1
            body = rng.choice([
                f"Please update my number to {p['phone']}.",
                f"My PAN is {p['pan']}, KYC still pending.",
                f"Refund not received. Email: {p['email']}",
            ])
            if p.get("aadhaar") and rng.random() < 0.5:
                a = p["aadhaar"]
                body += f" Aadhaar {a[:4]} {a[4:8]} {a[8:]}"
            out.add("support_tickets", ["id", "user_id", "subject", "body", "created_at"],
                    [ticket_id, p["id"], "Help needed", body, _ts(rng, p["created"])])
        for _ in range(rng.randint(1, 4)):
            notif_id += 1
            out.add("notifications", ["id", "recipient_type", "recipient_id", "kind", "payload", "created_at"],
                    [notif_id, "User", p["id"], rng.choice(["order_shipped", "price_drop", "welcome"]),
                     json.dumps({"to": p["email"], "template": "v2"}), _ts(rng, p["created"])])
        for _ in range(rng.randint(1, 6)):
            log_id += 1
            out.add("audit_log", ["id", "actor_id", "action", "ip", "user_agent", "created_at"],
                    [log_id, p["id"], rng.choice(["login", "update_profile", "place_order"]),
                     f"{rng.randint(1, 223)}.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}",
                     rng.choice(AGENTS), _ts(rng, NOW - timedelta(days=600))])
        session_id += 1
        out.add("sessions", ["id", "user_id", "token", "ip", "created_at"],
                [session_id, p["id"], "".join(rng.choice("abcdef0123456789") for _ in range(40)),
                 f"{rng.randint(1, 223)}.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}",
                 _ts(rng, NOW - timedelta(days=30))])
        if rng.random() < 0.15:
            referral_id += 1
            friend = f"{rng.choice(FIRST).lower()}.{rng.choice(LAST).lower()}{rng.randint(1000, 9999)}@gmail.com"
            out.add("referrals", ["id", "referrer_id", "referred_email", "created_at"],
                    [referral_id, p["id"], friend, _ts(rng, p["created"])])
        for _ in range(rng.choice([0, 1, 2])):
            out.add("wishlists", ["user_id", "product_id", "created_at"], [p["id"], rng.choice(products), _ts(rng, p["created"])])
    for s in range(1, len(seller_ids) + 1):
        notif_id += 1
        out.add("notifications", ["id", "recipient_type", "recipient_id", "kind", "payload", "created_at"],
                [notif_id, "Seller", s, "payout", json.dumps({"template": "payout"}), _ts(rng, NOW - timedelta(days=90))])

    out.flush(conn)
    for table in TABLES:
        if table not in ("follows", "wishlists"):
            conn.execute(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), coalesce(max(id), 1)) FROM {table}")
    conn.execute("ANALYZE")
    conn.commit()
    return {t: len(out.rows.get(t, ((), []))[1]) for t in TABLES}


def start_server(path: str):
    """Embedded Postgres from the `pgserver` package (pip install lopa[demo])."""
    try:
        import pgserver
    except ImportError as e:  # pragma: no cover - message only
        raise SystemExit("The demo needs an embedded Postgres: pip install 'lopa[demo]'") from e
    return pgserver.get_server(path, cleanup_mode="stop")


def create_database(admin_dsn: str, name: str) -> str:
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{name}"')
    # Works for TCP URLs and for Unix-socket ones (pgserver on Linux uses ?host=/tmp/...).
    return psycopg.conninfo.make_conninfo(admin_dsn, dbname=name)
