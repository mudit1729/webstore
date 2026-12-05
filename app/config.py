import os
from datetime import timedelta


class Config:
    """Base configuration. All values from env vars."""

    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-change-me")
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL", "postgresql://rangoli:rangoli@localhost:5432/rangoli"
    )
    # Fix Heroku/Railway postgres:// → postgresql://
    if SQLALCHEMY_DATABASE_URI.startswith("postgres://"):
        SQLALCHEMY_DATABASE_URI = SQLALCHEMY_DATABASE_URI.replace(
            "postgres://", "postgresql://", 1
        )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_size": 5,
        "max_overflow": 10,
        "pool_pre_ping": True,
    }

    # S3
    S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL", "")
    S3_ACCESS_KEY = os.environ.get("S3_ACCESS_KEY", "")
    S3_SECRET_KEY = os.environ.get("S3_SECRET_KEY", "")
    S3_BUCKET_NAME = os.environ.get("S3_BUCKET_NAME", "rangoli-images")
    S3_REGION = os.environ.get("S3_REGION", "auto")
    S3_PUBLIC_URL = os.environ.get("S3_PUBLIC_URL", "")

    # Gemini (reads supplier bills)
    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

    # App
    APP_URL = os.environ.get("APP_URL", "http://localhost:5000")
    # The code Google Search Console gives for its "HTML tag" check (just the
    # content="…" part); the site then carries it on every public page.
    GOOGLE_SITE_VERIFICATION = os.environ.get("GOOGLE_SITE_VERIFICATION", "").strip()

    # Remote MCP server (/mcp) for AI agents such as ChatGPT and Gemini.
    # MCP_OWNER_PASSWORD: asked once when an agent connects through OAuth (ChatGPT).
    # MCP_API_KEYS: "name=key,name2=key2" bearer keys for agents that send headers (Gemini CLI).
    # The MCP endpoint stays off until at least one of the two is set.
    MCP_OWNER_PASSWORD = os.environ.get("MCP_OWNER_PASSWORD", "")
    MCP_API_KEYS = os.environ.get("MCP_API_KEYS", "")

    # Rangoli Team and Master apps (/team, /master): off until STOCK_PASSWORD is set.
    # The phone stays signed in for PERMANENT_SESSION_LIFETIME; changing the
    # password signs every phone out.
    STOCK_PASSWORD = os.environ.get("STOCK_PASSWORD", "")
    # Master view (inventory, exhibitions, counts, profit and GST) asks for this
    # second, owner-only password. It must differ from STOCK_PASSWORD; until it
    # is set, Master stays shut and workers keep Record and Sale.
    STOCK_OWNER_PASSWORD = os.environ.get("STOCK_OWNER_PASSWORD", "")
    # Optional: the bill reader uses gemini-4-hydrogen unless this names another model.
    GEMINI_BILL_MODEL = os.environ.get("GEMINI_BILL_MODEL", "")
    PERMANENT_SESSION_LIFETIME = timedelta(days=120)
    # Send the session cookie back only when it changed. Sending it with every
    # answer let a sync already on its way put back an older cookie, locking
    # Master again right after it was unlocked. The stock app changes it once a
    # day instead (views._keep_signed_in), so the 120 days still run from the
    # last day it was used.
    SESSION_REFRESH_EACH_REQUEST = False

    # Security / request hardening
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = False
    MAX_CONTENT_LENGTH = 12 * 1024 * 1024  # 12 MB

    # Defaults for settings seed
    DEFAULT_USD_FX_RATE = os.environ.get("DEFAULT_USD_FX_RATE", "83.00")
    DEFAULT_WHATSAPP_NUMBER = os.environ.get(
        "DEFAULT_WHATSAPP_NUMBER", "919876543210"
    )


class DevelopmentConfig(Config):
    DEBUG = True
    SQLALCHEMY_ECHO = False
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL", "sqlite:///rangoli_dev.db"
    )
    SQLALCHEMY_ENGINE_OPTIONS = {}  # SQLite doesn't support pool_size


class ProductionConfig(Config):
    DEBUG = False
    SQLALCHEMY_ECHO = False
    PREFERRED_URL_SCHEME = "https"
    SESSION_COOKIE_SECURE = True

    @classmethod
    def init_app(cls, app):
        import logging
        import sys

        # Real checks, not asserts: `python -O` strips asserts, and the site
        # must never start with the public default key (it signs the cookies).
        if app.config["SECRET_KEY"] in ("", None, "dev-secret-change-me"):
            raise RuntimeError("SECRET_KEY must be set in production")

        # Stream logs to stdout for Railway
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(logging.INFO)
        formatter = logging.Formatter(
            "[%(asctime)s] %(levelname)s in %(module)s: %(message)s"
        )
        handler.setFormatter(formatter)
        app.logger.addHandler(handler)
        app.logger.setLevel(logging.INFO)
        app.logger.info("Rangoli Boutique starting in production mode")


class TestingConfig(Config):
    TESTING = True
    SITE_STATS_INLINE = True  # save website events straight away, so tests can see them
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {}


config_map = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}
