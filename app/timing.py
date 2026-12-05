"""How long each request took, and how much of it was the database.

Every response carries a Server-Timing header (db time and query count, then
the whole request), so slowness on the live site can be measured from
outside without signing in. At start-up the log says whether the database is
reached over Railway's private network or through its public proxy, which
adds a round trip over the internet to every query.
"""
from __future__ import annotations

import time

from flask import g, has_request_context
from sqlalchemy import event
from sqlalchemy.engine import make_url

PUBLIC_PROXY = (".rlwy.net", ".up.railway.app")  # Railway's public TCP proxy addresses


def _query_started(conn, cursor, statement, parameters, context, executemany):
    if has_request_context():
        g._query_started = time.perf_counter()


def _query_done(conn, cursor, statement, parameters, context, executemany):
    if has_request_context() and "_query_started" in g:
        g._db_ms = g.get("_db_ms", 0.0) + (time.perf_counter() - g.pop("_query_started")) * 1000
        g._db_queries = g.get("_db_queries", 0) + 1


def _request_started():
    g._request_started = time.perf_counter()
    g._db_ms, g._db_queries = 0.0, 0


def _add_header(response):
    total = (time.perf_counter() - g.get("_request_started", time.perf_counter())) * 1000
    response.headers["Server-Timing"] = (
        f'db;dur={g.get("_db_ms", 0.0):.1f};desc="{g.get("_db_queries", 0)} queries", app;dur={total:.1f}'
    )
    return response


def database_route(uri: str) -> str | None:
    """A warning when Postgres is reached through Railway's public proxy, else
    None. Never includes the password."""
    url = make_url(uri)
    if url.get_backend_name() != "postgresql" or not (url.host or "").endswith(PUBLIC_PROXY):
        return None
    return (
        f"The database ({url.host}:{url.port or 5432}, database {url.database}) is reached through a public "
        "address, so every query makes a round trip over the internet. On Railway, set DATABASE_URL to "
        "${{Postgres.DATABASE_URL}} (postgres.railway.internal) for much faster pages."
    )


def install(app) -> None:
    from app.extensions import db

    with app.app_context():
        engine = db.engine
    event.listen(engine, "before_cursor_execute", _query_started)
    event.listen(engine, "after_cursor_execute", _query_done)
    app.before_request(_request_started)
    app.after_request(_add_header)
    warning = database_route(app.config["SQLALCHEMY_DATABASE_URI"])
    if warning:
        app.logger.warning(warning)
