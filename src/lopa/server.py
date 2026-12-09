"""`lopa serve`: the local dashboard. Standard library only.

Security model, because this server can erase data:
  * binds to 127.0.0.1 only, and refuses requests whose Host header is not
    localhost (blocks DNS-rebinding pages from reaching it);
  * every API call needs the session token printed at startup;
  * erasing needs the plan id and the typed word ERASE, and runs the same
    re-planned, verified transaction as the CLI;
  * the page may load nothing from any other host (Content-Security-Policy),
    and responses never echo the person's identifiers back.
"""

from __future__ import annotations

import json
import mimetypes
import secrets
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, urlparse

from . import __version__, execute, ledger
from .config import Analysis, Config, analyze
from .db import connect
from .resolve import Subject, resolve

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
SUBJECT_FIELDS = ("email", "phone", "pan", "aadhaar", "id")


class App:
    """State shared by request handlers: the scan, plans awaiting review, the token."""

    def __init__(self, dsn: str, cfg: Config, demo: bool = False):
        self.dsn = dsn
        self.cfg = cfg
        self.demo = demo  # the page labels generated demo data as such
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.analysis: Analysis | None = None
        self.plans: dict[str, tuple[dict, Subject]] = {}  # plan id -> (plan, subject); memory only

    def context(self) -> execute.Context:
        return execute.Context(rules=self.cfg.rules(), profile=self.cfg.profile, tables=self.cfg.tables,
                               principal=self.cfg.principal, key=ledger.load_key())

    def scan(self, refresh: bool = False) -> Analysis:
        with self.lock:
            if self.analysis is None or refresh:
                with connect(self.dsn) as conn:
                    self.analysis = analyze(conn, self.cfg)
            return self.analysis

    # ---------- API ----------------------------------------------------------

    def overview(self, refresh: bool = False) -> dict:
        a = self.scan(refresh)
        rules = self.cfg.rules()
        tables = []
        by_table: dict[str, list] = {}
        for f in a.findings:
            by_table.setdefault(f.table, []).append(f)
        for name, t in sorted(a.catalog.tables.items()):
            tables.append({
                "name": t.short, "rows": t.est_rows, "columns": len(t.columns),
                "personal": [{"column": f.column, "kind": f.kind, "category": f.category, "confidence": f.confidence,
                              "source": f.source, "example": f.example} for f in by_table.get(name, [])],
                "has_primary_key": bool(t.primary_key),
            })
        links = [{"child": a.catalog.tables[l.child].short, "column": l.columns[0], "parent": a.catalog.tables[l.parent].short,
                  "source": l.source, "confidence": l.confidence, "containment": l.containment, "evidence": l.evidence,
                  "on_delete": l.on_delete} for l in a.graph.links]
        return {
            "version": __version__, "database": self._db_label(), "demo": self.demo,
            "principal": a.catalog.tables[a.graph.principal].short if a.graph.principal else None,
            "tables": tables, "links": links, "warnings": a.graph.warnings,
            "rules": {"meta": rules.meta, "obligations": [self._obligation(o) for o in rules.obligations]},
        }

    def find(self, body: dict) -> dict:
        a = self.scan()
        subject = self._subject(body)
        with connect(self.dsn) as conn:
            res = resolve(conn, a.catalog, a.graph, a.findings, subject, principal=self.cfg.principal)
        rows = [{**r.to_dict(), "table": a.catalog.tables[r.table].short} for r in res.all_rows()]
        return {"principal": a.catalog.tables[res.principal].short, "rows": rows,
                "distance": {a.catalog.tables[t].short: d for t, d in res.distance.items() if t in res.rows},
                "identifier_kinds": {k: len(v) for k, v in res.identifiers.items()}, "warnings": res.warnings}

    def plan(self, body: dict) -> dict:
        a = self.scan()
        subject = self._subject(body)
        ctx = self.context()
        with connect(self.dsn) as conn:
            p, res = execute.make_plan(conn, a.catalog, a.findings, a.graph, subject, ctx)
        if not res.rows:
            return {"empty": True, "warnings": res.warnings}
        self.plans[p.id] = (p.to_dict(), subject)
        doc = p.to_dict()  # a separate copy for the page: names shortened, scan snapshot dropped
        short = {name: t.short for name, t in a.catalog.tables.items()}
        for d in doc["decisions"]:
            d["table"] = short.get(d["table"], d["table"])
        for o in doc["operations"]:
            o["table"] = short.get(o["table"], o["table"])
        doc.pop("snapshot", None)
        doc["distance"] = {short[t]: d for t, d in res.distance.items() if t in res.rows}
        doc["citations"] = {o.id: self._obligation(o) for o in ctx.rules.obligations}
        return doc

    def erase(self, body: dict) -> dict:
        if body.get("confirm") != "ERASE":
            raise ValueError("type ERASE to confirm")
        stored = self.plans.get(str(body.get("plan_id")))
        if stored is None:
            raise ValueError("unknown or expired plan; prepare it again")
        doc, subject = stored
        try:
            receipt = execute.apply(self.dsn, doc, subject, self.context(), ledger_path=self.cfg.ledger)
        finally:
            self.plans.pop(doc["id"], None)  # a plan runs at most once, whatever happened
        self.analysis = None  # row counts changed
        return receipt

    def receipts(self) -> dict:
        ok, n, problem = ledger.verify(self.cfg.ledger)
        return {"path": self.cfg.ledger, "intact": ok, "checked": n, "problem": problem,
                "entries": list(reversed(ledger.entries(self.cfg.ledger)))}

    # ---------- helpers ------------------------------------------------------

    def _db_label(self) -> str:
        with connect(self.dsn) as conn:
            name, host, port = conn.execute(
                "SELECT current_database(), coalesce(inet_server_addr()::text, 'local socket'), "
                "coalesce(inet_server_port(), 0)").fetchone()
        return f"{name} @ {host.split('/')[0]}:{port}"

    @staticmethod
    def _obligation(o) -> dict:
        return {"id": o.id, "law": o.law, "provision": o.provision, "summary": o.summary, "source": o.source,
                "verified": o.verified, "period": o.period, "note": o.note}

    @staticmethod
    def _subject(body: dict) -> Subject:
        values = {k: (str(body[k]).strip() or None) for k in SUBJECT_FIELDS if body.get(k) not in (None, "")}
        if not values:
            raise ValueError("give an email, phone, PAN, Aadhaar or id")
        return Subject(**values)


class Handler(BaseHTTPRequestHandler):
    app: App
    server_version = "lopa"
    sys_version = ""

    def log_message(self, fmt, *args):  # quiet: request lines would print identifiers in query strings
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, doc) -> None:
        self._send(status, json.dumps(doc, default=str).encode(), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return host in ("127.0.0.1", "localhost", "::1")

    def _authorized(self) -> bool:
        return secrets.compare_digest(self.headers.get("X-Lopa-Token", ""), self.app.token)

    def do_GET(self):
        if not self._host_ok():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "lopa only answers on localhost"})
        path = urlparse(self.path).path
        if path.startswith("/api/"):
            if not self._authorized():
                return self._json(HTTPStatus.UNAUTHORIZED, {"error": "missing or wrong session token"})
            try:
                if path == "/api/overview":
                    refresh = parse_qs(urlparse(self.path).query).get("refresh") == ["1"]
                    return self._json(HTTPStatus.OK, self.app.overview(refresh))
                if path == "/api/receipts":
                    return self._json(HTTPStatus.OK, self.app.receipts())
            except Exception as e:  # noqa: BLE001 - every failure becomes a readable JSON error
                return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e).splitlines()[0]})
            return self._json(HTTPStatus.NOT_FOUND, {"error": "no such endpoint"})
        return self._static(path)

    def do_POST(self):
        if not self._host_ok():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "lopa only answers on localhost"})
        if not self._authorized():
            return self._json(HTTPStatus.UNAUTHORIZED, {"error": "missing or wrong session token"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > 64_000:
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "request too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("expected a JSON object")
            routes = {"/api/find": self.app.find, "/api/plan": self.app.plan, "/api/erase": self.app.erase}
            fn = routes.get(urlparse(self.path).path)
            if fn is None:
                return self._json(HTTPStatus.NOT_FOUND, {"error": "no such endpoint"})
            return self._json(HTTPStatus.OK, fn(body))
        except execute.PlanMismatch as e:
            return self._json(HTTPStatus.CONFLICT, {"error": str(e), "kind": "stale"})
        except execute.VerificationFailed as e:
            return self._json(HTTPStatus.CONFLICT, {"error": "rolled back: identifiers were still present after erasure",
                                                    "kind": "verification", "rows": len(e.residue)})
        except (ValueError, KeyError) as e:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e).splitlines()[0]})

    def _static(self, path: str) -> None:
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        if ".." in name or name.startswith(("/", "\\")):
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        res = resources.files("lopa").joinpath("web").joinpath(*name.split("/"))
        if not res.is_file():
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self._send(HTTPStatus.OK, res.read_bytes(), ctype)


def make_server(dsn: str, cfg: Config, port: int = 8765, demo: bool = False) -> tuple[ThreadingHTTPServer, App]:
    app = App(dsn, cfg, demo)
    handler = type("LopaHandler", (Handler,), {"app": app})
    return ThreadingHTTPServer(("127.0.0.1", port), handler), app


def serve(dsn: str, cfg: Config, port: int = 8765, open_browser: bool = True, demo: bool = False) -> None:
    httpd, app = make_server(dsn, cfg, port, demo)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/#token={app.token}"
    print(f"lopa dashboard: {url}\n(the token is in the part after #, which the browser never sends to any server)")
    print("Press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
