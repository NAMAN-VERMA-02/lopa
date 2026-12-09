import os
import subprocess
import tempfile

import psycopg
import pytest

from lopa import demo


@pytest.fixture(scope="session")
def pg_admin():
    """One embedded Postgres for the whole test run, or LOPA_TEST_DSN if set (CI)."""
    dsn = os.environ.get("LOPA_TEST_DSN")
    if dsn:
        yield dsn
        return
    base = os.environ.get("LOPA_TEST_PGDATA") or os.path.join(tempfile.gettempdir(), "lopa-test-pg")
    # pgserver gives pg_ctl 10 seconds; a loaded laptop can miss that, so retry.
    for attempt in range(3):
        try:
            server = demo.start_server(base)
            break
        except subprocess.TimeoutExpired:
            if attempt == 2:
                raise
    yield server.get_uri()


@pytest.fixture()
def fresh_db(pg_admin, request):
    """An empty database named after the test."""
    name = "t_" + request.node.name.lower().replace("[", "_").replace("]", "")[:50]
    return demo.create_database(pg_admin, name)


@pytest.fixture(scope="module")
def dukaan(pg_admin, request):
    """The demo marketplace with 300 users, built once per test module."""
    dsn = demo.create_database(pg_admin, "dukaan_" + request.module.__name__.split(".")[-1][:40])
    with psycopg.connect(dsn) as conn:
        demo.generate(conn, users=300, seed=11)
    return dsn
