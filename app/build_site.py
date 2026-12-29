"""Write the pages and files that are the same for everyone into a folder, for a host of its own: frontend/ serves them.
`LOCAL=true SITE_URL=https://... TURNSTILE_SITE_KEY=... python -m app.build_site frontend/dist`

Everything is asked from the app itself, so the pages, their headers and how long they are kept are never written twice.
Needs no database."""
import shutil
import sys
from pathlib import Path

from fastapi import Request
from fastapi.testclient import TestClient

from app.errors import SAFE
from app.main import app
from app.routes.web import STATIC, VERSIONED, show, version

PAGES = ("admin", "corrections", "downloads", "faq", "help", "leaderboard", "names", "review")  # nothing in them comes from the database
DOWN = "down"  # the plain results page, for when the API does not answer. Its script tries again
OF_ONE_REPLY = {"content-length", "content-encoding", "content-type", "etag", "vary"}  # the host makes its own


def group(address: str) -> str:
    """The rule in _headers that covers a file. Cloudflare allows 100 rules, so files share them."""
    parts = address.split("/")
    return "/".join([*parts[:3], "*"]) if parts[1] == "web" and len(parts) > 3 and parts[2] in (version(), "fonts") else \
        "/web/*" if parts[1] == "web" else address


def build(out: Path) -> dict[str, dict[str, str]]:
    if out.exists() and any(out.iterdir()) and not (out / "_headers").exists():
        raise SystemExit(f"{out} holds something else")
    shutil.rmtree(out, ignore_errors=True)
    files = {f"/{name}": f"{name}.html" for name in PAGES}
    files |= {f"/web/{name}": f"web/{name}" for name in STATIC} | {f"/web/{version()}/{name}": f"web/{version()}/{name}" for name in VERSIONED}
    rules: dict[str, dict[str, str]] = {}
    site = TestClient(app)
    for address, file in files.items():
        reply = site.get(address, headers={"accept": "text/html"})
        if reply.status_code != 200:
            raise SystemExit(f"{address} answers {reply.status_code}")
        headers = {k: v for k, v in reply.headers.items() if k not in OF_ONE_REPLY}
        if rules.setdefault(group(address), headers) != headers:
            raise SystemExit(f"{address} has other headers than the rest of {group(address)}")
        write(out / file, reply.content)
    plain = show(Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""}), "home")
    write(out / f"{DOWN}.html", bytes(plain.body))
    rules[f"/{DOWN}"] = {k: v for k, v in {**plain.headers, **{k.lower(): v for k, v in SAFE.items()}}.items() if k not in OF_ONE_REPLY}
    write(out / "_headers", "".join(f"{at}\n" + "".join(f"  ! {k}\n  {k}: {v}\n" for k, v in rule.items()) for at, rule in rules.items()).encode())
    return rules


def write(file: Path, body: bytes) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(body)


if __name__ == "__main__":
    print(f"{len(build(Path(sys.argv[1])))} rules")
