import asyncio
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from app.config import settings


async def main():
    async with httpx2.AsyncClient(
        headers={"X-Owner-Token": settings.owner_token.get_secret_value()}
    ) as http_client:
        transport = streamable_http_client(
            "http://127.0.0.1:8001/mcp",
            http_client=http_client,
        )

        async with Client(transport) as client:
            result = await client.call_tool(
                "get_task",
                {
                    "task_id": "cb3acc44-b78e-4dbf-aa33-b75521b6317d"
                },
            )

            print("GÖREVİN DETAYLI SONUCU:")
            for item in result.content:
                if hasattr(item, "text"):
                    print(item.text)


if __name__ == "__main__":
    asyncio.run(main())
