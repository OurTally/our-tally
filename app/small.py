"""Send a reply small and only once: compressed, and with a tag, so a phone that has it already gets 304 and no body.
A results page stays open for a whole night and asks every minute or two; most of the time nothing has changed."""
import gzip
import hashlib
from collections.abc import Callable, Coroutine
from functools import lru_cache
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute

ENOUGH = 500  # bytes. Below this, compressing saves nothing


@lru_cache(maxsize=512)  # many phones ask for the same few replies
def _compressed(body: bytes) -> bytes:
    return gzip.compress(body, 6, mtime=0)


def small(request: Request, reply: Response, compress: bool = True) -> Response:
    body = bytes(reply.body)
    tag = f'"{hashlib.sha256(body).hexdigest()[:20]}"'
    reply.headers["ETag"] = tag
    reply.headers["Vary"] = "Accept-Encoding"
    if tag in [t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",")]:
        kept = {k: v for k, v in reply.headers.items() if k not in ("content-length", "content-type")}
        return Response(status_code=304, headers=kept)
    if compress and len(body) >= ENOUGH and "gzip" in request.headers.get("accept-encoding", ""):
        reply.body = _compressed(body)
        reply.headers["Content-Encoding"] = "gzip"
        reply.headers["Content-Length"] = str(len(reply.body))
    return reply


class SmallRoute(APIRoute):
    """For JSON that is the same for everyone. Files, streams and errors pass as they are."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        answer = super().get_route_handler()

        async def handler(request: Request) -> Response:
            reply = await answer(request)
            plain = reply.status_code == 200 and reply.media_type == "application/json" and "etag" not in reply.headers
            return small(request, reply) if plain and hasattr(reply, "body") and "content-encoding" not in reply.headers else reply

        return handler
