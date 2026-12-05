from datetime import datetime, timezone
import re
from urllib.parse import urlsplit

from flask import g, has_request_context

from app.extensions import db


class Settings(db.Model):
    __tablename__ = "settings"

    key = db.Column(db.String(100), primary_key=True)
    value = db.Column(db.Text, nullable=False)
    updated_at = db.Column(
        db.DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    @staticmethod
    def preload():
        """Read every setting in one query; Settings.get then answers from it,
        for the rest of this request only."""
        if has_request_context():
            g._settings = {row.key: row.value for row in Settings.query.all()}

    @staticmethod
    def get(key, default=None):
        if has_request_context() and "_settings" in g:
            return g._settings.get(key, default)
        row = db.session.get(Settings, key)
        return row.value if row else default

    @staticmethod
    def set(key, value):
        row = db.session.get(Settings, key)
        if row:
            row.value = str(value)
        else:
            row = Settings(key=key, value=str(value))
            db.session.add(row)
        db.session.commit()
        if has_request_context():
            g.pop("_settings", None)  # a page's preloaded copy is now out of date
        return row

    @staticmethod
    def get_usd_rate():
        return float(Settings.get("usd_fx_rate", "83.00"))

    @staticmethod
    def get_whatsapp_number():
        return Settings.get("whatsapp_number", "919876543210")

    @staticmethod
    def get_instagram_posts():
        """Return list of Instagram post URLs."""
        import json
        raw = Settings.get("instagram_posts", "[]")
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []

    @staticmethod
    def _normalize_instagram_post_url(url):
        """Validate and normalize an Instagram post/reel URL."""
        if not url or not isinstance(url, str):
            raise ValueError("Instagram URL is required.")

        candidate = url.strip()
        parts = urlsplit(candidate)

        if parts.scheme.lower() != "https":
            raise ValueError("Instagram URL must use https://")
        if parts.username or parts.password:
            raise ValueError("Instagram URL must not include credentials.")

        host = (parts.hostname or "").lower()
        allowed_hosts = {"instagram.com", "www.instagram.com", "m.instagram.com"}
        if host not in allowed_hosts:
            raise ValueError("URL must be an instagram.com post or reel link.")

        path_parts = [p for p in parts.path.split("/") if p]
        if len(path_parts) != 2 or path_parts[0] not in {"p", "reel"}:
            raise ValueError("Use a direct Instagram /p/ or /reel/ URL.")

        slug = path_parts[1]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
            raise ValueError("Invalid Instagram post URL.")

        return f"https://www.instagram.com/{path_parts[0]}/{slug}"

    @staticmethod
    def add_instagram_post(url):
        """Add an Instagram post URL. Max 12 posts."""
        import json
        posts = Settings.get_instagram_posts()
        url = Settings._normalize_instagram_post_url(url)
        if url not in posts:
            posts.insert(0, url)  # newest first
            posts = posts[:12]
            Settings.set("instagram_posts", json.dumps(posts))
        return posts

    @staticmethod
    def remove_instagram_post(url_or_index):
        """Remove by 1-based index (the number /listinsta shows) or by URL
        substring. A whole number is only ever an index: one out of range
        removes nothing, rather than a post whose URL happens to hold those
        digits."""
        import json
        posts = Settings.get_instagram_posts()
        text = str(url_or_index if url_or_index is not None else "").strip()
        if not text:
            return None
        if text.isdigit():
            idx = int(text) - 1
            if 0 <= idx < len(posts):
                removed = posts.pop(idx)
                Settings.set("instagram_posts", json.dumps(posts))
                return removed
            return None
        for i, p in enumerate(posts):
            if text in p:
                removed = posts.pop(i)
                Settings.set("instagram_posts", json.dumps(posts))
                return removed
        return None

    def __repr__(self):
        return f"<Settings {self.key}={self.value}>"
