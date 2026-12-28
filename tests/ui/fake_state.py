"""What the pretend API remembers, and what its parts share."""
from typing import Annotated

import cv2
import numpy as np
from fastapi import Body, HTTPException, Response

from tests.ui.fake_data import Row, picture

Json = Annotated[Row, Body()]
state: Row = {"mode": "normal", "answers": [], "claim": 0, "reports": [], "flags": [], "skips": 0, "messages": None, "name": None, "struck": None,
              "active": None, "shared": []}


def problem(status: int, code: str, text: str, wait: int = 0) -> HTTPException:
    return HTTPException(status, {"code": code, "message": text}, {"Retry-After": str(wait)} if wait else None)


def busy() -> None:
    if state["mode"] == "busy":
        raise problem(429, "too_many_tries", "Too many tries. Please wait and try again.", 420)


def jpeg(image: np.ndarray, quality: int = 70) -> Response:
    return Response(cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes(), media_type="image/jpeg")


def photo(which: int) -> Response:
    return jpeg(picture(which))
