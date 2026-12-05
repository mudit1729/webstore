"""Fetch or decode a product photo handed over by an AI agent.

Agents pass either a public https URL (ChatGPT turns an uploaded file into a
download link) or base64 bytes. Every photo goes through the same
validate_image() as every other upload: size limits, real-image check, EXIF
stripped, re-encoded as JPEG, turned upright and shrunk like the phone app's photos.
"""
from __future__ import annotations

import base64
import binascii
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx

from app.services.image_service import ALLOWED_CONTENT_TYPES, MAX_FILE_SIZE, shop_photo, validate_image

MAX_REDIRECTS = 3
TIMEOUT_SECONDS = 15


class PhotoError(ValueError):
    """The photo could not be used; the message is safe to show the agent."""


def _check_public_host(host: str | None, port: int) -> None:
    """Refuse hosts that resolve to private, loopback or link-local addresses."""
    if not host:
        raise PhotoError("The photo URL has no host name.")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise PhotoError(f"Could not find the server {host}.") from None
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise PhotoError("The photo URL points at a private address; use a public https link.")


def fetch_photo(url: str) -> bytes:
    """Download a photo from a public https URL and return sanitised JPEG bytes."""
    url = (url or "").strip()
    for _ in range(MAX_REDIRECTS + 1):
        parts = urlsplit(url)
        if parts.scheme != "https":
            raise PhotoError("The photo URL must start with https://")
        if parts.username or parts.password:
            raise PhotoError("The photo URL must not contain a user name or password.")
        _check_public_host(parts.hostname, parts.port or 443)

        try:
            with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
                with client.stream("GET", url, headers={"User-Agent": "RangoliBoutique-MCP/1.0"}) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise PhotoError("The photo URL redirected without a location.")
                        url = urljoin(url, location)
                        continue
                    if response.status_code != 200:
                        raise PhotoError(f"The photo URL returned HTTP {response.status_code}.")
                    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if content_type and content_type not in ALLOWED_CONTENT_TYPES and content_type != "application/octet-stream":
                        raise PhotoError(f"The link is not a JPEG, PNG or WebP photo (it is {content_type}).")
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data) > MAX_FILE_SIZE:
                            raise PhotoError("The photo is larger than 10 MB.")
        except httpx.HTTPError as exc:
            raise PhotoError(f"Could not download the photo: {exc.__class__.__name__}.") from exc
        return sanitise(bytes(data))
    raise PhotoError("The photo URL redirected too many times.")


def decode_photo(encoded: str) -> bytes:
    """Decode base64 photo bytes (a data: URL prefix is allowed)."""
    encoded = (encoded or "").strip()
    if encoded.startswith("data:"):
        encoded = encoded.partition(",")[2]
    if len(encoded) > MAX_FILE_SIZE * 4 // 3 + 8:
        raise PhotoError("The photo is larger than 10 MB.")
    try:
        raw = base64.b64decode(encoded, validate=False)
    except (binascii.Error, ValueError):
        raise PhotoError("photo_base64 is not valid base64.") from None
    return sanitise(raw)


def sanitise(raw: bytes) -> bytes:
    """Check the photo (size, a real image), then keep it as the phone app
    does: upright and at most 2,000 pixels on its longest side."""
    try:
        validate_image(raw)
        return shop_photo(raw)
    except ValueError as exc:
        raise PhotoError(str(exc)) from exc
