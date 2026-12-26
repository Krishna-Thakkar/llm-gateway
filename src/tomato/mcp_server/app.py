"""The MCP server at `/mcp`. One token from the settings opens it, and every tool only reads."""

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from tomato.mcp_server.tools import ControlPlane, Tools
from tomato.shared.errors import error_body
from tomato.shared.settings import Settings, get_settings

INSTRUCTIONS = """\
Numbers about an LLM gateway: spend, usage, provider health, live prompts and single requests.
Amounts are in Indian rupees. Days are calendar days in India."""


class TokenCheck:
    """Refuses everything without the token, except the health check."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        """The whole header is compared, so that a different scheme is refused as well."""
        self._app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Compare in constant time, and pass the request on."""
        if scope["type"] == "http" and scope["path"] != "/healthz":
            given = dict(scope["headers"]).get(b"authorization", b"")
            if not secrets.compare_digest(given, self._expected):
                message = "Send the token in the header 'Authorization: Bearer <token>'"
                body = error_body(message, "invalid_request_error", "invalid_token")
                refusal = JSONResponse(body, 401, {"www-authenticate": "Bearer"})
                await refusal(scope, receive, send)
                return
        await self._app(scope, receive, send)


async def healthz(_: Request) -> JSONResponse:
    """Liveness check."""
    return JSONResponse({"status": "ok"})


def create_app(settings: Settings) -> Starlette:
    """Build the server. Without a token it does not start, because then it would be open."""
    token = settings.mcp_token.get_secret_value()
    if not token:
        raise RuntimeError("MCP_TOKEN is not set")
    control = ControlPlane(settings)

    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[None]:
        """Close the connections at the end."""
        yield
        await control.close()

    server = MCPServer("Tomato", instructions=INSTRUCTIONS, lifespan=lifespan, log_level="WARNING")
    tools = Tools(control)
    for tool in (
        tools.spend_by_team,
        tools.usage_summary,
        tools.provider_health,
        tools.live_prompt_version,
        tools.find_traces,
    ):
        server.add_tool(tool, annotations=ToolAnnotations(read_only_hint=True))
    server.custom_route("/healthz", methods=["GET"])(healthz)
    app = server.streamable_http_app(
        # Every request stands alone, so a restart loses nothing.
        stateless_http=True,
        json_response=True,
        # Caddy decides which host names it serves. Requests of web pages are still refused.
        transport_security=TransportSecuritySettings(validate_host=False),
    )
    app.add_middleware(TokenCheck, token=token)
    return app


app = create_app(get_settings())
