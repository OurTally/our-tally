"""Compare our front with the API behind it, here or after a deploy. Only reads. Prints what differs, or OK.
python frontend/check.py https://FRONT https://API"""
import sys
import time

import httpx

front, api = (httpx.Client(base_url=at, headers={"accept": "text/html"}, timeout=90) for at in sys.argv[1:3])
KEEP = ("content-type", "cache-control", "content-security-policy", "x-content-type-options", "referrer-policy", "permissions-policy",
        "x-robots-tag", "location", "content-disposition")
wrong: list[str] = []


def same(path: str) -> httpx.Response:
    a, b, kept = front.get(path), api.get(path), front.get(path, headers={"accept-encoding": "identity"})
    if kept.content != a.content:
        wrong.append(f"{path}: the second time it is another reply")
    if a.status_code != b.status_code or a.content != b.content:
        wrong.append(f"{path}: {a.status_code} and {len(a.content)} bytes, the API {b.status_code} and {len(b.content)}")
    for name in KEEP:
        if a.headers.get(name) != b.headers.get(name):
            wrong.append(f"{path}: {name} is {a.headers.get(name)}, the API says {b.headers.get(name)}")
    return a


elections = [e for e in api.get("/elections").json()["items"] if e["slug"]]
pages = ["/", "/faq", "/help", "/help?level=7", "/review", "/admin", "/corrections", "/downloads", "/leaderboard", "/names", "/find",
         "/by-elections", "/faq?election=2022&office=mp", "/2027", "/2027/president", "/no-such-page", "/web/no-such-file.js", "/web/0123456789/js/home.js",
         "/config", "/elections", "/leaders", "/station/x", "/form/x", *(f"/{e['slug']}" for e in elections), *(f"/{e['slug']}/parties" for e in elections)]
for page in pages:
    text = same(page).text
    if page in ("/", "/faq"):  # everything that page loads
        for part in sorted({p.split('"')[0] for p in text.split('="')[1:] if p.startswith("/web/")}):
            same(part)
for file in ("/web/js/home.js", "/web/icon.svg", "/web/manifest.webmanifest", "/web/sw.js", "/web/share-1.png", "/web/map/data/001.json"):
    same(file)

tag = front.get("/2027/president").headers.get("etag", "")
if tag and front.get("/2027/president", headers={"if-none-match": tag}).status_code != 304:
    wrong.append("an unchanged page is sent again in full")
if httpx.get(f"{front.base_url}//example.com/", timeout=90).status_code not in (404, 400):
    wrong.append("//example.com/ is not refused")
kept = []
for _ in range(4):
    began = time.monotonic()
    kept.append((front.get("/elections").headers.get("cf-cache-status"), round(time.monotonic() - began, 3)))
print("the same public reply four times (kept, seconds):", kept)
print("\n".join(wrong) or "OK")
sys.exit(bool(wrong))
