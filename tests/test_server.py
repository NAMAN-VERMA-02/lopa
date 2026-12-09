import json
import threading
import urllib.request
from urllib.error import HTTPError

import psycopg
import pytest

from lopa import demo
from lopa.config import Config
from lopa.server import make_server


@pytest.fixture()
def api(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setenv("LOPA_KEY", "ef" * 32)
    with psycopg.connect(fresh_db) as c:
        demo.generate(c, users=120, seed=5)
        email = c.execute("SELECT u.email FROM users u JOIN orders o ON o.buyer_id = u.id ORDER BY u.id LIMIT 1").fetchone()[0]
    httpd, app = make_server(fresh_db, Config(ledger=str(tmp_path / "l.jsonl")), port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def call(path, body=None, token=app.token, host=None):
        req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={"X-Lopa-Token": token, "Content-Type": "application/json"})
        if host:
            req.add_header("Host", host)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read()), r.headers
        except HTTPError as e:
            return e.code, json.loads(e.read()), e.headers

    yield call, email
    httpd.shutdown()


def test_token_and_host_are_required(api):
    call, _ = api
    assert call("/api/overview", token="wrong")[0] == 401
    assert call("/api/overview", host="evil.example")[0] == 403


def test_overview_lists_personal_data_and_inferred_links(api):
    call, _ = api
    status, doc, headers = call("/api/overview")
    assert status == 200 and doc["principal"] == "users"
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert any(l["source"] == "name" and l["column"] == "buyer_id" for l in doc["links"])


def test_plan_then_erase_once(api):
    call, email = api
    status, found, _ = call("/api/find", {"email": email})
    assert status == 200 and found["rows"]
    assert email not in json.dumps(found), "the API must not echo the identifier"
    status, plan, _ = call("/api/plan", {"email": email})
    assert status == 200 and plan["hash"] and plan["citations"]["dpdp-s12-3"]["verified"]
    assert call("/api/erase", {"plan_id": plan["id"], "confirm": "erase"})[0] == 400
    status, receipt, _ = call("/api/erase", {"plan_id": plan["id"], "confirm": "ERASE"})
    assert status == 200 and receipt["residue_outside_kept_rows"] == 0
    assert call("/api/erase", {"plan_id": plan["id"], "confirm": "ERASE"})[0] == 400  # a plan runs once
    status, receipts, _ = call("/api/receipts")
    assert receipts["intact"] and receipts["checked"] == 1


def test_bad_input_is_a_readable_error(api):
    call, _ = api
    status, doc, _ = call("/api/plan", {})
    assert status == 400 and "email" in doc["error"]
