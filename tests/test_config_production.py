"""ProductionConfig.init_app guards and the module-level Postgres URL fix."""
import importlib.util
import logging
import sys
from pathlib import Path

import pytest
from flask import Flask

from app.config import ProductionConfig, config_map


def make_app(**overrides):
    flask_app = Flask("prod-config-test")
    flask_app.config.update(
        SECRET_KEY="a-real-secret",
        TELEGRAM_BOT_TOKEN="tok",
        TELEGRAM_WEBHOOK_SECRET="hook",
    )
    flask_app.config.update(overrides)
    return flask_app


@pytest.fixture
def clean_logger():
    """Give each test a fresh app logger state and remove any handler we add."""
    flask_app = make_app()
    logger = flask_app.logger
    before_handlers = list(logger.handlers)
    before_level = logger.level
    yield flask_app
    for h in list(logger.handlers):
        if h not in before_handlers:
            logger.removeHandler(h)
    logger.setLevel(before_level)


@pytest.mark.parametrize("bad_key", ["dev-secret-change-me", "", None])
def test_default_or_empty_secret_key_is_refused(bad_key):
    flask_app = make_app(SECRET_KEY=bad_key)
    with pytest.raises(RuntimeError, match="SECRET_KEY must be set in production"):
        ProductionConfig.init_app(flask_app)


def test_valid_config_adds_stdout_info_handler(clean_logger, capsys):
    flask_app = clean_logger
    before = list(flask_app.logger.handlers)
    ProductionConfig.init_app(flask_app)
    added = [h for h in flask_app.logger.handlers if h not in before]
    assert len(added) == 1
    handler = added[0]
    assert isinstance(handler, logging.StreamHandler)
    assert handler.stream is sys.stdout
    assert handler.level == logging.INFO
    assert flask_app.logger.level == logging.INFO
    fmt = handler.formatter._fmt
    assert "%(levelname)s" in fmt and "%(message)s" in fmt

    # The handler's stream is whatever sys.stdout was at init time; the startup
    # message must have gone through the logger without error.
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello", None, None)
    assert "INFO" in handler.format(record) and "hello" in handler.format(record)


def test_production_registered_in_config_map():
    assert config_map["production"] is ProductionConfig
    assert ProductionConfig.DEBUG is False
    assert ProductionConfig.SESSION_COOKIE_SECURE is True


def test_postgres_scheme_is_rewritten(monkeypatch):
    """Config line 14: a postgres:// DATABASE_URL becomes postgresql://."""
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@host:5432/db")
    path = Path(sys.modules["app.config"].__file__)
    spec = importlib.util.spec_from_file_location("app_config_isolated", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # not registered in sys.modules
    assert module.Config.SQLALCHEMY_DATABASE_URI == "postgresql://u:p@host:5432/db"
    assert module.ProductionConfig.SQLALCHEMY_DATABASE_URI == "postgresql://u:p@host:5432/db"
