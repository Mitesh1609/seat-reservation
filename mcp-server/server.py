import os
from typing import Any, TypedDict

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations


mcp = MCPServer(
    "Seat Reservation",
    version="0.1.0",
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


class AvailableSeatsResult(TypedDict):
    """Available seat numbers and their count for a show."""

    show_id: int
    available_seats: list[str]
    available_count: int

async def _login() -> str:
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

            if not isinstance(access_token, str) or not access_token:
                raise ToolError("Authentication response did not include an access token")

            return access_token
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


async def _fetch_show(show_id: int) -> dict[str, Any]:
    access_token = await _login()

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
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

        if status_code == 404:
            raise ToolError("Show not found") from error
        if status_code in (401, 403):
            raise ToolError("Authentication failed") from error
        if 500 <= status_code < 600:
            raise ToolError("Reservation service unavailable") from error

        raise ToolError("Unable to fetch show details") from error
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
    )
