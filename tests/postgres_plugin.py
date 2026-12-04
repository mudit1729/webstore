"""Run the tests on Postgres instead of SQLite: `PYTHONPATH=tests pytest -p postgres_plugin`.

Each app the tests build gets its own throwaway database, dropped at the end.
Postgres-only bugs (row locks, unique-key clashes, LIKE escapes) don't show on
SQLite. The server comes from the usual libpq settings (PGHOST, PGUSER,
PGPASSWORD); with none set it is localhost.
"""
import itertools
import os

import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

HOST = os.environ.get("PGHOST", "localhost")
_numbers = itertools.count()
_made: list[str] = []


def _admin(sql: str) -> None:
    conn = psycopg2.connect(dbname="postgres", host=HOST)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    with conn.cursor() as cur:
        cur.execute(sql)
    conn.close()


def pytest_configure(config):
    import app as app_pkg
    from app.config import config_map

    real_create_app = app_pkg.create_app

    def create_app(config_name=None):
        name = f"rangoli_test_{os.getpid()}_{next(_numbers)}"
        _admin(f'CREATE DATABASE "{name}"')
        _made.append(name)
        conn = psycopg2.connect(dbname=name, host=HOST)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("CREATE SEQUENCE IF NOT EXISTS dress_id_seq START WITH 1001")
        conn.close()
        cls = config_map.get(config_name, config_map["development"])
        saved = cls.__dict__.get("SQLALCHEMY_DATABASE_URI")
        cls.SQLALCHEMY_DATABASE_URI = f"postgresql://{HOST}/{name}"
        try:
            return real_create_app(config_name)
        finally:
            if saved is None:
                del cls.SQLALCHEMY_DATABASE_URI
            else:
                cls.SQLALCHEMY_DATABASE_URI = saved

    app_pkg.create_app = create_app


def pytest_unconfigure(config):
    from app.extensions import db

    try:
        db.engine.dispose()
    except Exception:  # noqa: S110 - no app was ever made
        pass
    for name in _made:
        try:
            _admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        except Exception as exc:
            print(f"could not drop {name}: {exc}")
