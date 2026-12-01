"""Remote MCP server for AI agents (ChatGPT, Gemini, Claude) at /mcp.

See app/asgi.py for how it is served next to the Flask website.
"""
from __future__ import annotations

import logging

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request

from app.mcp_server.auth import CONSENT_PATH, SCOPE, StoreAuthProvider
from app.mcp_server.tools import SERVER_INSTRUCTIONS, register_tools

logger = logging.getLogger(__name__)

MCP_PATH = "/mcp"


def mcp_enabled(flask_app) -> bool:
    """The endpoint is served only once a way to sign in has been configured."""
    return bool(flask_app.config.get("MCP_OWNER_PASSWORD") or flask_app.config.get("MCP_API_KEYS"))


def build_mcp_server(flask_app) -> MCPServer:
    app_url = flask_app.config["APP_URL"].rstrip("/")
    provider = StoreAuthProvider(flask_app, issuer_url=app_url)

    mcp = MCPServer(
        name="rangoli-boutique",
        title="Rangoli Boutique catalogue",
        description="Search, add and update the products on rangoli-boutique.com",
        instructions=SERVER_INSTRUCTIONS,
        website_url=app_url,
        version="1.0.0",
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=app_url,
            resource_server_url=f"{app_url}{MCP_PATH}",
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[SCOPE],
            # One resource per issuer here, and API keys carry no audience.
            validate_token_resource=False,
        ),
    )
    register_tools(mcp, flask_app)

    @mcp.custom_route(CONSENT_PATH, methods=["GET", "POST"], include_in_schema=False)
    async def consent(request: Request):
        return await provider.consent_page(request)

    if not provider.owner_password:
        logger.info("MCP: MCP_OWNER_PASSWORD not set, so OAuth sign-in (ChatGPT) is off; API keys only")
    if not provider.api_keys:
        logger.info("MCP: no MCP_API_KEYS set; agents must sign in with OAuth")
    return mcp
