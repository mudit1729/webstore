# Remote MCP server: AI agents for the catalogue

`https://www.rangoli-boutique.com/mcp` lets AI agents (ChatGPT, Gemini CLI, Claude)
search, add and update products in the store database: the same products the
website and the Telegram bot use.

## Tools

| Tool | What it does |
|---|---|
| `search_products` | Words, status, category and price filters; newest first |
| `get_product` | One product: description, options, photo, web page |
| `store_overview` | Counts by status, top categories and tags, newest products |
| `add_product` | New product as a **draft** with the next code (D-xxxx); optional photo |
| `update_product` | Title, price, description, categories, tags, options |
| `set_product_photo` | Replace the shop photo (public https link or base64) |
| `set_product_status` | Publish, hide, or mark sold out (publishing needs a photo) |
| `discard_draft` | Delete a draft; published products can only be hidden |

Every change goes into `audit_log` with `admin_id = 0` and
`payload.via = "mcp"` plus the name of the app that made it.

## Turning it on (Railway)

The endpoint is off until one of these variables is set on the Railway service that
serves www.rangoli-boutique.com (in this project it is the one named `worker`; the
service named `web` has no settings and does not serve the site):

| Variable | Used by | Value |
|---|---|---|
| `MCP_OWNER_PASSWORD` | ChatGPT (OAuth) | A long password. The owner types it once when an app connects. |
| `MCP_API_KEYS` | Gemini CLI, Claude, scripts | `name=key` pairs, comma-separated. Make a key with `python -c "import secrets; print(secrets.token_urlsafe(32))"` |

`APP_URL` must be the address agents use, `https://www.rangoli-boutique.com`;
it is the OAuth issuer. The start command now runs `uvicorn app.asgi:app`, which
serves the website and `/mcp` from one process, and `flask db upgrade` creates
the three `mcp_oauth_*` tables on deploy.

## Connecting ChatGPT

1. In ChatGPT, turn on developer mode (Settings → Apps & Connectors → Advanced)
   and add a custom MCP server / connector.
2. URL: `https://www.rangoli-boutique.com/mcp`. Authentication: **OAuth**.
3. ChatGPT registers itself and opens the "Connect an app to your store" page.
   Type the owner password and press **Allow**.

Access tokens last an hour and refresh for 30 days. To cut an app off, delete
its rows from `mcp_oauth_tokens` (or all rows to sign every app out).

## Connecting Gemini CLI

```bash
gemini mcp add --transport http rangoli https://www.rangoli-boutique.com/mcp --header "Authorization: Bearer <key from MCP_API_KEYS>"
```

## Running locally

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
FLASK_APP="app:create_app()" .venv/bin/flask db upgrade
MCP_API_KEYS="local=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" \
  APP_URL=http://localhost:8765 .venv/bin/uvicorn app.asgi:app --port 8765
```

Tests: `.venv/bin/python -m pytest tests/test_mcp.py`.
