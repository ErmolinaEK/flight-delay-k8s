"""Small RESP2 client for a single authenticated numeric Redis feature."""
import asyncio
import math
import os
import re
from contextlib import suppress

from fastapi import HTTPException


def command(*args):
    parts = [arg.encode("utf-8") for arg in args]
    return b"*%d\r\n" % len(parts) + b"".join(
        b"$%d\r\n" % len(p) + p + b"\r\n" for p in parts
    )


async def route_rate(key):
    if not isinstance(key, str) or not re.fullmatch(r"flight:[a-z0-9_-]{1,48}", key):
        raise HTTPException(400, "Invalid feature key")
    try:
        async with asyncio.timeout(2):
            reader, writer = await asyncio.open_connection(
                os.environ["DB_HOST"], int(os.getenv("DB_PORT", "6379")), limit=512
            )
            try:
                writer.write(command("AUTH", os.environ["DB_USERNAME"], os.environ["DB_PASSWORD"]))
                await writer.drain()
                if await reader.readline() != b"+OK\r\n":
                    raise ValueError("AUTH failed")
                writer.write(command("GET", key))
                await writer.drain()
                header = await reader.readline()
                if header == b"$-1\r\n":
                    raise HTTPException(404, "Unknown feature key")
                if not header.startswith(b"$") or not 1 <= (size := int(header[1:])) <= 64:
                    raise ValueError("Invalid feature format")
                value = float(await reader.readexactly(size))
                if await reader.readexactly(2) != b"\r\n" or not math.isfinite(value) or not 0 <= value <= 1:
                    raise ValueError("Invalid route rate")
                return value
            finally:
                writer.close()
                with suppress(OSError):
                    await writer.wait_closed()
    except (KeyError, OSError, ValueError, asyncio.IncompleteReadError):
        raise HTTPException(503, "Feature store unavailable or invalid value") from None
