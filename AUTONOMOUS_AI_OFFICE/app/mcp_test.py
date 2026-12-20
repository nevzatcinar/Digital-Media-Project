import asyncio
from mcp import Client


async def main():
    async with Client("http://127.0.0.1:8001/mcp") as client:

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