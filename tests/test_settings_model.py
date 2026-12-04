"""Settings model: key/value store, rates, Instagram post list."""
import json

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.settings import Settings


@pytest.fixture
def app(tmp_path):
    class Cfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'settings.db'}"
        REDIS_URL = ""
        GEMINI_API_KEY = ""

    config_map["settings-test"] = Cfg
    flask_app = create_app("settings-test")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
    config_map.pop("settings-test", None)


def url(n):
    return f"https://www.instagram.com/p/Post{n}"


def test_get_default_set_and_update(app):
    assert Settings.get("nope") is None
    assert Settings.get("nope", "d") == "d"
    row = Settings.set("k", 5)
    assert row.value == "5" and Settings.get("k") == "5"  # stored as text
    Settings.set("k", "six")
    assert Settings.get("k") == "six" and Settings.query.count() == 1
    assert "k=six" in repr(row)


def test_usd_rate_and_whatsapp_defaults_and_overrides(app):
    assert Settings.get_usd_rate() == 83.0
    assert Settings.get_whatsapp_number() == "919876543210"
    Settings.set("usd_fx_rate", "84.5")
    Settings.set("whatsapp_number", "910000000000")
    assert Settings.get_usd_rate() == 84.5
    assert Settings.get_whatsapp_number() == "910000000000"


@pytest.mark.parametrize("raw", ["not json", "", None])
def test_instagram_posts_bad_json_gives_empty_list(app, raw):
    if raw is None:
        db.session.add(Settings(key="instagram_posts", value="null"))
        db.session.commit()
        # "null" parses to None, not a list: current behaviour
        assert Settings.get_instagram_posts() is None
    else:
        Settings.set("instagram_posts", raw)
        assert Settings.get_instagram_posts() == []


def test_instagram_posts_empty_by_default(app):
    assert Settings.get_instagram_posts() == []


@pytest.mark.parametrize("raw,expected", [
    ("https://instagram.com/p/AbC_1-x", "https://www.instagram.com/p/AbC_1-x"),
    ("  https://m.instagram.com/reel/Z9/?igsh=abc#frag  ", "https://www.instagram.com/reel/Z9"),
    ("https://WWW.Instagram.com/p/abc/", "https://www.instagram.com/p/abc"),
])
def test_normalize_accepts_and_canonicalises(raw, expected):
    assert Settings._normalize_instagram_post_url(raw) == expected


@pytest.mark.parametrize("raw,message", [
    (None, "required"),
    ("", "required"),
    (123, "required"),
    ("http://www.instagram.com/p/abc", "https"),
    ("https://user:pw@www.instagram.com/p/abc", "credentials"),
    ("https://user@www.instagram.com/p/abc", "credentials"),
    ("https://evil.com/p/abc", "instagram.com"),
    ("https://instagram.com.evil.com/p/abc", "instagram.com"),
    ("https://www.instagram.com/stories/abc", "/p/"),
    ("https://www.instagram.com/p/", "/p/"),
    ("https://www.instagram.com/p/abc/extra", "/p/"),
    ("https://www.instagram.com/p/a$b", "Invalid"),
    ("https://www.instagram.com/p/a%20b", "Invalid"),
])
def test_normalize_rejects(raw, message):
    with pytest.raises(ValueError) as exc:
        Settings._normalize_instagram_post_url(raw)
    assert message in str(exc.value)


def test_add_instagram_post_newest_first_no_duplicates_and_cap(app):
    assert Settings.add_instagram_post(url(1)) == [url(1)]
    assert Settings.add_instagram_post("https://instagram.com/p/Post2/") == [url(2), url(1)]
    assert Settings.add_instagram_post(url(1)) == [url(2), url(1)]  # duplicate ignored
    for n in range(3, 20):
        Settings.add_instagram_post(url(n))
    posts = Settings.get_instagram_posts()
    assert len(posts) == 12 and posts[0] == url(19) and url(1) not in posts
    assert json.loads(Settings.get("instagram_posts")) == posts


def test_add_instagram_post_rejects_bad_url_without_saving(app):
    with pytest.raises(ValueError):
        Settings.add_instagram_post("https://evil.com/p/x")
    assert Settings.get_instagram_posts() == []


def test_remove_by_index_and_url_fragment(app):
    for n in (1, 2, 3, 4):
        Settings.add_instagram_post(url(n))  # stored: 4,3,2,1
    assert Settings.remove_instagram_post(1) == url(4)
    assert Settings.remove_instagram_post("2") == url(2)  # string index
    assert Settings.get_instagram_posts() == [url(3), url(1)]
    assert Settings.remove_instagram_post(" Post1 ") == url(1)  # substring match
    assert Settings.get_instagram_posts() == [url(3)]


def test_remove_misses_return_none_and_change_nothing(app):
    Settings.add_instagram_post(url(1))
    assert Settings.remove_instagram_post("5") is None   # string index out of range, no substring match
    assert Settings.remove_instagram_post("0") is None
    assert Settings.remove_instagram_post("zzz") is None
    assert Settings.get_instagram_posts() == [url(1)]


def test_a_number_out_of_range_removes_nothing_even_if_a_url_holds_its_digits(app):
    Settings.add_instagram_post("https://www.instagram.com/p/abc123")
    assert Settings.remove_instagram_post("99") is None
    assert Settings.remove_instagram_post("123") is None
    assert Settings.get_instagram_posts() == ["https://www.instagram.com/p/abc123"]
    # a URL piece that isn't a bare number still matches
    assert Settings.remove_instagram_post("abc123") == "https://www.instagram.com/p/abc123"


def test_remove_out_of_range_int_index_returns_none(app):
    Settings.add_instagram_post(url(1))
    assert Settings.remove_instagram_post(5) is None
    assert Settings.remove_instagram_post(0) is None
    assert Settings.remove_instagram_post("") is None
    assert Settings.remove_instagram_post(None) is None
    assert Settings.get_instagram_posts() == [url(1)]
    assert Settings.remove_instagram_post(1) == url(1)
