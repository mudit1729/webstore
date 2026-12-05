"""ASGI entry point: the Flask website plus the remote MCP server.

    uvicorn app.asgi:app --host 0.0.0.0 --port $PORT

Requests to /mcp, the OAuth endpoints (/authorize, /token, /register,
/revoke, /.well-known/...) and /mcp/authorize/confirm go to the MCP server;
everything else goes to the Flask app unchanged. If neither
MCP_OWNER_PASSWORD nor MCP_API_KEYS is set, only the website is served.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from asgiref.sync import sync_to_async
from asgiref.wsgi import WsgiToAsgi, WsgiToAsgiInstance
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Mount

from app import create_app
from app.mcp_server import MCP_PATH, build_mcp_server, mcp_enabled

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
WEB_THREADS = 12  # pages served at once by each uvicorn worker (the database pool holds 15)


class _PooledInstance(WsgiToAsgiInstance):
    # asgiref runs every WSGI request on one shared thread (thread_sensitive),
    # so a worker served one page or photo at a time and the rest queued.
    run_wsgi_app = sync_to_async(
        WsgiToAsgiInstance.__dict__["run_wsgi_app"].func, thread_sensitive=False,
        executor=ThreadPoolExecutor(max_workers=WEB_THREADS, thread_name_prefix="web"),
    )


class PooledWsgiToAsgi(WsgiToAsgi):
    """WsgiToAsgi that serves requests side by side on a thread pool."""

    async def __call__(self, scope, receive, send):
        await _PooledInstance(self.wsgi_application, self.duplicate_header_limit)(scope, receive, send)


def build_asgi_app(flask_app):
    website = PooledWsgiToAsgi(flask_app)
    if not mcp_enabled(flask_app):
        flask_app.logger.info("MCP server off: set MCP_OWNER_PASSWORD or MCP_API_KEYS to turn it on")
        return website

    mcp = build_mcp_server(flask_app)
    host = urlsplit(flask_app.config["APP_URL"]).hostname or ""
    if host in LOCAL_HOSTS:
        # Local development: the SDK turns on DNS-rebinding protection for localhost.
        asgi_app = mcp.streamable_http_app(
            streamable_http_path=MCP_PATH, stateless_http=True, json_response=True, host="127.0.0.1"
        )
    else:
        # Public server: every MCP request already needs a token, and requests
        # arrive under the custom domain and the Railway domain.
        asgi_app = mcp.streamable_http_app(
            streamable_http_path=MCP_PATH,
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
    asgi_app.router.routes.append(Mount("/", app=website))
    return asgi_app


flask_app = create_app()
app = build_asgi_app(flask_app)
