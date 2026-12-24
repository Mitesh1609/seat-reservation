import asyncio
import os
import time
from typing import Any, TypedDict

import httpx
import jwt
from mcp.server import MCPServer
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import AnyHttpUrl


AUTH0_DOMAIN = os.environ["AUTH0_DOMAIN"]
render_url = os.getenv("RENDER_EXTERNAL_URL")
AUTH0_AUDIENCE = (
    f"{render_url.rstrip('/')}/mcp"
    if render_url
    else os.environ["AUTH0_AUDIENCE"]
)
AUTH0_ISSUER = f"https://{AUTH0_DOMAIN}/"


def _transport_security(url: AnyHttpUrl) -> TransportSecuritySettings:
    """Trust only the public MCP address, independent of the container's bind address."""
    if not url.host or "*" in url.host or url.username or url.password:
        raise ValueError("AUTH0_AUDIENCE must identify a single MCP host without credentials")

    hosts = [f"{url.host}:{url.port}"]
    if (url.scheme, url.port) in {("https", 443), ("http", 80)}:
        hosts.append(url.host)

    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=[f"{url.scheme}://{host}" for host in hosts],
    )


class Auth0TokenVerifier(TokenVerifier):
    """Verify incoming MCP tokens independently of the Java service account."""

    def __init__(self) -> None:
        self.jwks = jwt.PyJWKClient(f"{AUTH0_ISSUER}.well-known/jwks.json", timeout=5)

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not header.get("kid"):
                return None

            # PyJWKClient caches Auth0's public keys and can fetch new ones on rotation.
            key = await asyncio.to_thread(self.jwks.get_signing_key, header["kid"])
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=AUTH0_ISSUER,
                audience=AUTH0_AUDIENCE,
                options={"require": ["iss", "aud", "exp", "sub"]},
            )
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, OSError):
            return None

        client_id = claims.get("azp") or claims.get("client_id")
        scope = claims.get("scope", "")
        if not isinstance(client_id, str) or not client_id or not isinstance(scope, str):
            return None
        if not claims["sub"] or type(claims["exp"]) is not int:
            return None

        return AccessToken(
            token=token,
            client_id=client_id,
            subject=claims["sub"],
            scopes=scope.split(),
            expires_at=claims["exp"],
            resource=AUTH0_AUDIENCE,
        )


resource_url = AnyHttpUrl(AUTH0_AUDIENCE)
auth_settings = AuthSettings(
    issuer_url=AnyHttpUrl(AUTH0_ISSUER),
    resource_server_url=resource_url,
    required_scopes=["read:shows"],
    validate_token_resource=True,
)

mcp = MCPServer(
    "Seat Reservation",
    version="0.1.0",
    auth=auth_settings,
    token_verifier=Auth0TokenVerifier(),
    instructions=(
        "This server provides read-only information about shows and seat "
        "availability. Use list_available_seats when a user asks which seats "
        "are available, and use get_show_details when full show information is "
        "needed. Seat availability reflects the state at the time of the tool "
        "call and may change afterward. Never claim that a seat has been "
        "reserved, and never request or expose credentials or access tokens."
    ),
)

JAVA_API_BASE_URL = os.getenv("JAVA_API_BASE_URL",
                              "https://seat-reservation-ha81.onrender.com")
TOKEN_REFRESH_MARGIN_SECONDS = 30.0

_cached_access_token: str | None = None
_access_token_expires_at = 0.0
_access_token_lock = asyncio.Lock()


class AvailableSeatsResult(TypedDict):
    """Available seat numbers and their count for a show."""

    show_id: int
    available_seats: list[str]
    available_count: int


async def _login() -> tuple[str, float]:
    username = os.getenv("MCP_SERVICE_USERNAME")
    password = os.getenv("MCP_SERVICE_PASSWORD")

    if not username or not password:
        raise ToolError("Service account credentials are not configured")

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(
                f"{JAVA_API_BASE_URL}/web/v1/auth/login",
                json={
                    "username": username,
                    "password": password,
                },
            )
            response.raise_for_status()
            response_data = response.json()

            if not isinstance(response_data, dict):
                raise ToolError("Invalid authentication response")

            access_token = response_data.get("access_token")
            expires_in = response_data.get("expires_in")

            if not isinstance(access_token, str) or not access_token:
                raise ToolError("Authentication response did not include an access token")
            if (isinstance(expires_in, bool)
                    or not isinstance(expires_in, (int, float))
                    or expires_in <= 0):
                raise ToolError("Authentication response did not include a valid expiry")

            return access_token, float(expires_in)
    except httpx.HTTPStatusError as error:
        status_code = error.response.status_code

        if status_code in (401, 403):
            raise ToolError("Service account authentication failed") from error
        if 500 <= status_code < 600:
            raise ToolError("Reservation service unavailable") from error

        raise ToolError("Unable to authenticate service account") from error
    except httpx.RequestError as error:
        raise ToolError("Reservation service unavailable") from error
    except ValueError as error:
        raise ToolError("Invalid authentication response") from error


def _has_valid_cached_token() -> bool:
    return (_cached_access_token is not None
            and time.monotonic() < _access_token_expires_at - TOKEN_REFRESH_MARGIN_SECONDS)


async def _get_access_token() -> str:
    global _cached_access_token, _access_token_expires_at

    if _has_valid_cached_token():
        assert _cached_access_token is not None
        return _cached_access_token

    async with _access_token_lock:
        if _has_valid_cached_token():
            assert _cached_access_token is not None
            return _cached_access_token

        access_token, expires_in = await _login()
        _cached_access_token = access_token
        _access_token_expires_at = time.monotonic() + expires_in
        return access_token


async def _invalidate_access_token(rejected_token: str) -> None:
    global _cached_access_token, _access_token_expires_at

    async with _access_token_lock:
        if _cached_access_token == rejected_token:
            _cached_access_token = None
            _access_token_expires_at = 0.0


async def _fetch_show(show_id: int) -> dict[str, Any]:
    access_token = await _get_access_token()

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            for attempt in range(2):
                try:
                    response = await client.get(
                        f"{JAVA_API_BASE_URL}/web/v1/show/{show_id}",
                        headers={
                            "Authorization": f"Bearer {access_token}",
                        },
                    )
                    response.raise_for_status()
                    return response.json()
                except httpx.HTTPStatusError as error:
                    status_code = error.response.status_code

                    if status_code == 401 and attempt == 0:
                        await _invalidate_access_token(access_token)
                        access_token = await _get_access_token()
                        continue
                    if status_code == 404:
                        raise ToolError("Show not found") from error
                    if status_code in (401, 403):
                        raise ToolError("Authentication failed") from error
                    if 500 <= status_code < 600:
                        raise ToolError("Reservation service unavailable") from error

                    raise ToolError("Unable to fetch show details") from error

            raise ToolError("Unable to fetch show details")
    except httpx.RequestError as error:
        raise ToolError("Reservation service unavailable") from error


@mcp.tool(
    annotations=ToolAnnotations(
        title="MCP Server Status",
        read_only_hint=True,
        open_world_hint=False,
    )
)
def get_server_status() -> str:
    """Check whether the seat-reservation MCP server is running."""
    return "Seat-reservation MCP server is running."

@mcp.tool(
    annotations=ToolAnnotations(
        title="Application Health",
        read_only_hint=True,
        open_world_hint=False,
    )
)
async def get_application_health() -> dict[str, str]:
    """Check whether the Java seat-reservation application is running."""
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.get(
            f"{JAVA_API_BASE_URL}/actuator/health/liveness"
        )
        response.raise_for_status()
        response_data = response.json()
        return {"status": str(response_data["status"])}


@mcp.tool(
    annotations=ToolAnnotations(
        title="Show Details",
        read_only_hint=True,
        open_world_hint=False,
    )
)
async def get_show_details(show_id: int) -> dict[str, Any]:
    """Get a show's seat information and availability counts using its ID."""
    return await _fetch_show(show_id)


@mcp.tool(
    annotations=ToolAnnotations(
        title="Available Seats",
        read_only_hint=True,
        open_world_hint=False,
    )
)
async def list_available_seats(show_id: int) -> AvailableSeatsResult:
    """List the currently available seat numbers for a show."""
    show_details = await _fetch_show(show_id)
    available_seats = [
        seat["seat_number"]
        for seat in show_details.get("seats", [])
        if seat.get("status") == "available"
    ]
    return {
        "show_id": show_id,
        "available_seats": available_seats,
        "available_count": len(available_seats),
    }


if __name__ == "__main__":
    host = os.getenv("MCP_SERVER_HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))

    mcp.run(
        transport="streamable-http",
        host=host,
        port=port,
        transport_security=_transport_security(resource_url),
    )
