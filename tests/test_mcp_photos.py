"""Photos handed over by AI agents: URL fetching (SSRF guard, redirects, limits) and base64."""
import base64
import io
import socket

import httpx
import pytest
from PIL import Image as PILImage

from app.mcp_server import photos
from app.mcp_server.photos import PhotoError, decode_photo, fetch_photo


def png_bytes(size=(6, 4)):
    buf = io.BytesIO()
    PILImage.new("RGB", size, (9, 99, 199)).save(buf, format="PNG")
    return buf.getvalue()


def is_jpeg(data, size=(6, 4)):
    img = PILImage.open(io.BytesIO(data))
    return img.format == "JPEG" and img.size == size


PUBLIC = "93.184.216.34"


@pytest.fixture
def net(monkeypatch):
    """Fake DNS + HTTP. net.routes maps url -> handler(request) -> httpx.Response."""
    class Net:
        routes = {}
        requested = []
        resolved = {}

    n = Net()
    n.routes, n.requested, n.resolved = {}, [], {}

    def getaddrinfo(host, port, type=0):
        ip = n.resolved.get(host, PUBLIC)
        if ip is None:
            raise socket.gaierror("nope")
        ips = ip if isinstance(ip, list) else [ip]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in ips]

    def handler(request):
        n.requested.append((str(request.url), request.headers.get("user-agent")))
        route = n.routes.get(str(request.url))
        if route is None:
            return httpx.Response(404)
        return route(request) if callable(route) else route

    real_client = httpx.Client
    monkeypatch.setattr(photos.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(photos.httpx, "Client",
                        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    return n


def ok(body, ctype="image/png"):
    return httpx.Response(200, content=body, headers={"content-type": ctype})


# --- fetch_photo -------------------------------------------------------------

def test_fetch_returns_sanitised_jpeg(net):
    net.routes["https://img.example.com/a.png"] = ok(png_bytes())
    out = fetch_photo("  https://img.example.com/a.png  ")
    assert is_jpeg(out)
    assert net.requested == [("https://img.example.com/a.png", "RangoliBoutique-MCP/1.0")]


def test_fetch_accepts_octet_stream_and_missing_content_type_and_charset_params(net):
    net.routes["https://x.com/1"] = ok(png_bytes(), "application/octet-stream")
    net.routes["https://x.com/2"] = httpx.Response(200, content=png_bytes())
    net.routes["https://x.com/3"] = ok(png_bytes(), "IMAGE/PNG; charset=binary")
    for n in "123":
        assert is_jpeg(fetch_photo(f"https://x.com/{n}"))


@pytest.mark.parametrize("url,message", [
    ("", "must start with https://"),
    (None, "must start with https://"),
    ("http://x.com/a.png", "must start with https://"),
    ("ftp://x.com/a.png", "must start with https://"),
    ("//x.com/a.png", "must start with https://"),
    ("https://user:pw@x.com/a.png", "user name or password"),
    ("https://user@x.com/a.png", "user name or password"),
    ("https:///a.png", "no host name"),
])
def test_fetch_rejects_bad_urls_without_any_request(net, url, message):
    with pytest.raises(PhotoError, match=message):
        fetch_photo(url)
    assert net.requested == []


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1", "0.0.0.0",
                                "172.16.0.1", "100.64.0.1"])
def test_fetch_refuses_private_loopback_and_link_local(net, ip):
    net.resolved["evil.example.com"] = ip
    with pytest.raises(PhotoError, match="private address"):
        fetch_photo("https://evil.example.com/a.png")
    assert net.requested == []


def test_fetch_refuses_when_any_resolved_address_is_private(net):
    net.resolved["mixed.example.com"] = [PUBLIC, "10.1.1.1"]
    with pytest.raises(PhotoError, match="private address"):
        fetch_photo("https://mixed.example.com/a.png")


def test_fetch_unresolvable_host(net):
    net.resolved["gone.example.com"] = None
    with pytest.raises(PhotoError, match="Could not find the server gone.example.com"):
        fetch_photo("https://gone.example.com/a.png")


def test_fetch_follows_redirects_and_rechecks_each_hop(net):
    net.routes["https://a.com/1"] = httpx.Response(302, headers={"location": "/2"})
    net.routes["https://a.com/2"] = httpx.Response(301, headers={"location": "https://b.com/3"})
    net.routes["https://b.com/3"] = ok(png_bytes())
    assert is_jpeg(fetch_photo("https://a.com/1"))
    assert [u for u, _ in net.requested] == ["https://a.com/1", "https://a.com/2", "https://b.com/3"]


def test_fetch_redirect_to_private_host_is_blocked(net):
    net.resolved["internal.example.com"] = "10.0.0.1"
    net.routes["https://a.com/1"] = httpx.Response(302, headers={"location": "https://internal.example.com/x"})
    with pytest.raises(PhotoError, match="private address"):
        fetch_photo("https://a.com/1")
    assert len(net.requested) == 1


def test_fetch_redirect_to_http_is_blocked(net):
    net.routes["https://a.com/1"] = httpx.Response(302, headers={"location": "http://a.com/2"})
    with pytest.raises(PhotoError, match="https://"):
        fetch_photo("https://a.com/1")


def test_fetch_redirect_without_location(net):
    net.routes["https://a.com/1"] = httpx.Response(302)
    with pytest.raises(PhotoError, match="without a location"):
        fetch_photo("https://a.com/1")


def test_fetch_too_many_redirects(net):
    net.routes["https://a.com/loop"] = httpx.Response(302, headers={"location": "https://a.com/loop"})
    with pytest.raises(PhotoError, match="redirected too many times"):
        fetch_photo("https://a.com/loop")
    assert len(net.requested) == photos.MAX_REDIRECTS + 1


def test_fetch_non_200(net):
    net.routes["https://a.com/x"] = httpx.Response(403)
    with pytest.raises(PhotoError, match="HTTP 403"):
        fetch_photo("https://a.com/x")
    with pytest.raises(PhotoError, match="HTTP 404"):
        fetch_photo("https://a.com/missing")


def test_fetch_wrong_content_type(net):
    net.routes["https://a.com/page"] = ok(b"<html>", "text/html; charset=utf-8")
    with pytest.raises(PhotoError, match=r"not a JPEG, PNG or WebP photo \(it is text/html\)"):
        fetch_photo("https://a.com/page")


def test_fetch_too_large(net, monkeypatch):
    monkeypatch.setattr(photos, "MAX_FILE_SIZE", 100)
    net.routes["https://a.com/big"] = ok(b"\x00" * 101)
    with pytest.raises(PhotoError, match="larger than 10 MB"):
        fetch_photo("https://a.com/big")


def test_fetch_not_actually_an_image(net):
    net.routes["https://a.com/fake.png"] = ok(b"definitely not a picture")
    with pytest.raises(PhotoError, match="Invalid image file"):
        fetch_photo("https://a.com/fake.png")


def test_fetch_network_error_is_wrapped(net, monkeypatch):
    def boom(request):
        raise httpx.ConnectTimeout("slow")

    net.routes["https://a.com/slow"] = boom
    with pytest.raises(PhotoError, match="Could not download the photo: ConnectTimeout"):
        fetch_photo("https://a.com/slow")


def test_fetch_uses_port_from_url_for_dns(net, monkeypatch):
    seen = []
    orig = photos.socket.getaddrinfo
    monkeypatch.setattr(photos.socket, "getaddrinfo", lambda h, p, type=0: seen.append(p) or orig(h, p, type=type))
    net.routes["https://a.com:8443/x"] = ok(png_bytes())
    fetch_photo("https://a.com:8443/x")
    assert seen == [8443]


# --- decode_photo ------------------------------------------------------------

def test_decode_plain_base64():
    out = decode_photo(base64.b64encode(png_bytes()).decode())
    assert is_jpeg(out)


def test_decode_data_url_prefix_and_whitespace():
    enc = base64.b64encode(png_bytes()).decode()
    assert is_jpeg(decode_photo(f"  data:image/png;base64,{enc}\n"))


@pytest.mark.parametrize("bad", ["", None, "   ", "data:image/png;base64,"])
def test_decode_empty_is_invalid_image(bad):
    with pytest.raises(PhotoError, match="Invalid image file"):
        decode_photo(bad)


def test_decode_bad_base64_padding():
    with pytest.raises(PhotoError, match="not valid base64"):
        decode_photo("abcde")  # wrong length: binascii.Error


def test_decode_valid_base64_of_non_image():
    with pytest.raises(PhotoError, match="Invalid image file"):
        decode_photo(base64.b64encode(b"hello world").decode())


def test_decode_oversized_string_rejected_early(monkeypatch):
    monkeypatch.setattr(photos, "MAX_FILE_SIZE", 30)
    with pytest.raises(PhotoError, match="larger than 10 MB"):
        decode_photo("A" * 100)


def test_photo_error_is_a_value_error():
    assert issubclass(PhotoError, ValueError)


def test_photos_come_out_upright_and_no_bigger_than_the_apps():
    """Like the shop's app: a phone photo stored sideways (EXIF orientation 6)
    is turned upright, and the longest side is cut to 2,000 pixels."""
    img = PILImage.new("RGB", (3000, 1500), (9, 99, 199))
    exif = img.getexif()
    exif[0x0112] = 6  # "turn 90° clockwise to view"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    out = decode_photo(base64.b64encode(buf.getvalue()).decode())
    assert is_jpeg(out, size=(1000, 2000))
    assert not PILImage.open(io.BytesIO(out)).getexif()
