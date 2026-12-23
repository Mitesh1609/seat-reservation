import anyio
import os

from mcp import Client


async def main() -> None:
    show_id_text = input("Enter show ID: ")
    show_id = int(show_id_text)
    host = os.getenv("MCP_SERVER_HOST", "127.0.0.1")
    port = os.getenv("PORT", "8000")

    async with Client(f"http://{host}:{port}/mcp") as client:
        tools = await client.list_tools()
        print("Available tools:", [tool.name for tool in tools.tools])

        status_result = await client.call_tool("get_server_status", {})
        print("Tool response:", status_result.content[0].text)

        health_result = await client.call_tool("get_application_health", {})
        print("Tool response:", health_result.content[0].text)

        get_show_result = await client.call_tool(
            "get_show_details",
            {"show_id": show_id},
        )
        if get_show_result.is_error:
            print(get_show_result.content[0].text)
        else:
            print("Show details:", get_show_result.structured_content)

        available_seats_result = await client.call_tool(
            "list_available_seats",
            {"show_id": show_id},
        )
        if available_seats_result.is_error:
            print(available_seats_result.content[0].text)
        else:
            print("Available seats:", available_seats_result.structured_content)


if __name__ == "__main__":
    anyio.run(main)
