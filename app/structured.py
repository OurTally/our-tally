"""What search engines may read about a page in their own format (schema.org): where it is, and on the first page who we are.
Never votes, leaders or counts, and no type that makes us look like an office of the state."""
import json
from typing import Any

from app.words import t


def _script(what: dict[str, Any]) -> str:
    """Data, not a script, so the content policy lets it stand in the page. "<" is written so that no name can end it."""
    said = json.dumps({"@context": "https://schema.org", **what}, ensure_ascii=False, separators=(",", ":"))
    return f'<script type="application/ld+json">{said.replace("<", "\\u003c")}</script>'


def path(ours: str, steps: list[tuple[str, str]]) -> str:
    """The path at the top of the page. A step without an address leads nowhere, and is left out. The last one is the page itself."""
    there = [(address, name) for address, name in steps[:-1] if address] + steps[-1:]
    if len(there) < 2:
        return ""
    return _script({"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": n, "name": name, **({"item": ours + address} if address else {})} for n, (address, name) in enumerate(there, 1)]})


def who_we_are(ours: str) -> str:
    us = {"@type": "Organization", "@id": f"{ours}/#us", "name": t("site.name"), "url": f"{ours}/", "logo": f"{ours}/web/icon.svg", "description": t("search.other.about")}
    return _script({"@graph": [us, {"@type": "WebSite", "name": t("site.name"), "url": f"{ours}/", "publisher": {"@id": us["@id"]}}]})
