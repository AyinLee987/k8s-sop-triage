"""R445. Fixed TCP forwarder in a disposable fourth container with no host ports."""

import asyncio


async def pump(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


async def forward(client, response):
    upstream = None
    tasks = []
    try:
        replies, upstream = await asyncio.open_connection("redis", 6379)
        tasks = [
            asyncio.create_task(pump(client, upstream)),
            asyncio.create_task(pump(replies, response)),
        ]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if upstream:
            upstream.close()
        response.close()


async def main():
    async with await asyncio.start_server(forward, "0.0.0.0", 6379) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
