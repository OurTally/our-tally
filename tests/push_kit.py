"""A push service that stands in for the network, for the tests of invitations."""
import base64
import socket
from typing import Any

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid

from app.db import Row, tx

PHONE_KEY = ec.generate_private_key(ec.SECP256R1())
SECRET = b"0123456789abcdef"
KEY = Vapid()
KEY.generate_keys()


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


KEYS = {"auth": b64(SECRET), "p256dh": b64(PHONE_KEY.public_key().public_bytes(
    serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))}


def sql(query: str, *args: Any) -> list[Row]:
    with tx() as c:
        done = c.execute(query, args or None)
        return done.fetchall() if done.description else []


class PushService:
    """Stands in for the network: keeps every request, and answers with `status`."""

    def __init__(self) -> None:
        self.requests: list[requests.PreparedRequest] = []
        self.status: dict[str, int] = {}

    def send(self, _adapter: Any, request: requests.PreparedRequest, **_: Any) -> requests.Response:
        self.requests.append(request)
        reply = requests.Response()
        reply.status_code = self.status.get(str(request.url), 201)
        reply.headers["Location"] = "https://169.254.169.254/"
        reply.url, reply.request, reply._content = str(request.url), request, b""
        return reply

    def take(self) -> list[str]:
        """The addresses messaged since the last look."""
        seen = [str(r.url) for r in self.requests]
        self.requests.clear()
        return seen


def addresses(*ips: str) -> Any:
    real = socket.getaddrinfo

    def lookup(host: Any, port: Any, *args: Any, **kw: Any) -> Any:
        if "push" in str(host) or "googleapis" in str(host):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]
        return real(host, port, *args, **kw)
    return lookup
