import os
import httpx
from mcp.server import MCPServer
from typing import Any, TypedDict
from mcp.server.mcpserver.exceptions import ToolError


mcp = MCPServer("Seat Reservation")

JAVA_API_BASE_URL = os.getenv("JAVA_API_BASE_URL",
                              "https://seat-reservation-ha81.onrender.com")

class AvailableSeatsResult(TypedDict):
     show_id: int
     available_seats: list[str]
     available_count: int

async def _fetch_show(show_id : int) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=60.0) as client:
            try:
                response = await client.get(
                    f"{JAVA_API_BASE_URL}/web/v1/show/{show_id}",
                    headers={
                        "Authorization":"Bearer "
                    }
                )
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as error:
                statusCode = error.response.status_code
                if statusCode == 404:
                    raise ToolError("Show not Found") from error
                if statusCode == 403  or statusCode == 401:
                    raise ToolError("Authentication Failed") from error
                if 500 <= statusCode < 600:
                    raise ToolError("reservation service unavailable") from error
                raise ToolError("Unable to fetch show details") from error
            except httpx.RequestError as error:
                raise ToolError("reservation service unavailable") from error

@mcp.tool()
def get_server_status() -> str:
    """Check whether the seat-reservation MCP server is running."""
    return "Seat-reservation MCP server is running."

@mcp.tool()
async def get_application_health() -> dict:
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.get(
            f"{JAVA_API_BASE_URL}/actuator/health/liveness"
        )
        response.raise_for_status()
        return response.json()

@mcp.tool()
async def get_show_details(show_id : int) -> dict[str, Any]:
    return await _fetch_show(show_id)

@mcp.tool()
async def list_available_seats(show_id : int) -> AvailableSeatsResult:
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
    mcp.run(transport="streamable-http",host=os.getenv("MCP_SERVER_HOST", "127.0.0.1") 
            ,port=int(os.getenv("PORT", 8000)))