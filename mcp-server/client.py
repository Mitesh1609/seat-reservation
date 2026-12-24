import os

import anyio
from mcp import Client
from mcp.client.oauth import BrowserAuth, RegisteredClient, ServerSettings


async def main() -> None:
    show_id_text = input("Enter show ID: ")
    show_id = int(show_id_text)
    server_url = os.environ["AUTH0_AUDIENCE"]
    issuer = f"https://{os.environ['AUTH0_DOMAIN']}/"
    settings = ServerSettings(
        client=RegisteredClient(issuer=issuer, client_id=os.environ["AUTH0_CLIENT_ID"]),
        redirect_uri="http://127.0.0.1:3030/{issuer_hash}/callback",
        scopes=["read:shows"],
    )
    auth = BrowserAuth("Seat Reservation MCP Client", server_settings={server_url: settings})

    async with Client(server_url, auth=auth) as client:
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
