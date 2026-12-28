"""Long answers come as a stream of events, so that the connection is never silent."""
import json
from contextlib import suppress
from typing import Any


def joined(raw: bytes) -> dict[str, Any] | None:
    """The events as one reply. None when it broke off: the usage comes last, so without it something is missing."""
    whole: dict[str, Any] = {}
    text = ""
    with suppress(ValueError):  # a line cut in half
        for line in raw.splitlines():
            if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":
                event = json.loads(line[5:])
                whole |= {k: v for k, v in event.items() if v is not None}
                text += "".join((choice.get("delta") or {}).get("content") or "" for choice in event.get("choices") or ())
    if not whole or (not whole.get("usage") and (text or not whole.get("error"))):
        return None
    return whole | {"choices": [{"message": {"content": text}}]}
