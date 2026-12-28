"""What every public read shares: its limit, its parameters and how long a reply may be kept."""
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from app.auth import cookie_sha
from app.limits import limit as limit_action
from app.small import SmallRoute

FRESH = "public, max-age=5"


def reporter_of(request: Request) -> str | None:
    """The hash that stands for whoever sends a mark. The reporter cookie comes first, so a person who reports before
    they start helping stays one reporter. A helper without it is known by the helper cookie."""
    cookie = request.cookies.get("reporter") or request.cookies.get("helper")
    return cookie_sha(cookie) if cookie else None


def counted(*actions: str) -> Any:
    """Count this request against its limits before anything else, also when the rest of it is not valid."""
    def check(request: Request) -> None:
        for action in actions:
            limit_action(action, request, reporter_of(request))

    return Depends(check)


def may_be_kept(response: Response) -> None:
    """These replies are the same for everyone, so a CDN can answer for us. Never use this where a cookie is set."""
    response.headers["Cache-Control"] = FRESH


def public_reads() -> APIRouter:
    return APIRouter(route_class=SmallRoute, dependencies=[counted("read"), Depends(may_be_kept)])


Limit = Annotated[int, Query(ge=1, le=2000)]
Cursor = Annotated[str, Query(max_length=100, pattern=r"^[^\x00]*$")]
Id = Annotated[int, Query(ge=0, lt=2**63)]
Office = Literal["president", "governor", "senator", "woman_representative", "mp", "mca"]
