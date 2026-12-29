"""The pages served apart from the API (frontend/). Who a visitor is may only be told by our own front."""
import json
import re
from pathlib import Path

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from app import limits
from app.build_site import DOWN, OF_ONE_REPLY, PAGES, build
from app.main import app

SECRET = "a-made-up-secret-of-32-characters"


def network(ip: str, **headers: str) -> str:
    return limits.network(Request({"type": "http", "client": (ip, 1), "headers": [
        (k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]}))


def test_only_our_own_front_may_say_who_the_visitor_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """Otherwise one person could look like many networks, and agree with their own answers."""
    visitor, someone = network("10.0.0.1"), network("10.0.0.9")
    claims = {"ourtally_visitor": "10.0.0.1"}
    assert network("10.0.0.9", **claims, ourtally_proxy="") == someone  # no secret is set: nobody is believed
    monkeypatch.setattr(limits.settings, "proxy_secret", SECRET)
    assert network("10.0.0.9", **claims, ourtally_proxy=SECRET) == visitor
    for guess in ({}, {"ourtally_proxy": ""}, {"ourtally_proxy": SECRET[:-1]}, {"ourtally_proxy": "é"}):
        assert network("10.0.0.9", **claims, **guess) == someone
    monkeypatch.setattr(limits.settings, "client_ip_header", "CF-Connecting-IP")  # someone who asks the API directly
    assert network("10.0.0.8", **claims, cf_connecting_ip="10.0.0.9") == someone


def test_the_built_pages_are_what_the_api_sends(tmp_path: Path) -> None:
    out = tmp_path / "dist"
    build(out)
    rules = {at: dict(re.findall(r"^  ([^!:]+): (.+)$", lines, re.MULTILINE))
             for at, lines in re.findall(r"^(/\S+)\n((?:  .+\n)+)", (out / "_headers").read_text(), re.MULTILINE)}
    site = TestClient(app)
    for name in PAGES:
        reply = site.get(f"/{name}")
        assert (out / f"{name}.html").read_bytes() == reply.content
        assert rules[f"/{name}"] == {k: v for k, v in reply.headers.items() if k not in OF_ONE_REPLY}
    assert rules[f"/{DOWN}"]["cache-control"] == "no-store"
    config = re.sub(r"^\s*//.*$|\s//.*$", "", Path("frontend/wrangler.jsonc").read_text(), flags=re.MULTILINE)
    assert json.loads(config)["assets"]["run_worker_first"] == [f"/{name}" for name in PAGES]


def test_the_build_never_empties_a_folder_that_is_not_its_own(tmp_path: Path) -> None:
    (tmp_path / "mine").write_text("keep")
    with pytest.raises(SystemExit):
        build(tmp_path)
    assert (tmp_path / "mine").exists()
