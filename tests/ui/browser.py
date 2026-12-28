"""What the browser checks in tests/ui share: the pretend API's controls, screenshots and the list of flows."""
import json
import re
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Page, expect

OUT = Path(sys.argv[1])
BASE = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:58110"
problems: list[str] = []
where = {"folder": OUT}  # where shot() saves


def fake(path: str = "", method: str = "GET") -> Any:
    with urllib.request.urlopen(urllib.request.Request(f"{BASE}/_fake{path}", method=method)) as reply:
        return json.load(reply)


def watch(page: Page, name: str, allowed: tuple[int, ...] = ()) -> None:
    """Note every console error and page error, except failed replies this check asked for."""
    def console(m: Any) -> None:
        if m.type in ("error", "warning") and not any(f"status of {code}" in m.text for code in allowed) \
                and "ERR_INTERNET_DISCONNECTED" not in m.text and "ERR_FAILED" not in m.text:
            problems.append(f"{name}: {m.text}")
    page.on("console", console)
    page.on("pageerror", lambda e: problems.append(f"{name}: {e}"))


def no_codes(page: Page, at: str) -> None:
    """People do not know station codes, so no public page has one: not in words, not in texts for screen readers."""
    words = page.evaluate("""() => [document.title, document.body.textContent, ...[...document.querySelectorAll('*')].flatMap((e) =>
        ['aria-label', 'alt', 'title', 'placeholder', 'value'].map((name) => e.getAttribute(name) ?? ''))].join(' ')""")
    if found := re.search(r"(?<![0-9a-f])[0-9]{15}(?![0-9a-f])", words):
        problems.append(f"{at}: shows the code {found[0]}")


def fits(page: Page, name: str) -> None:
    wide = page.evaluate("""() => { const w = document.documentElement.clientWidth;
        const out = [...document.querySelectorAll('body *')].filter(e => e.getBoundingClientRect().right > w + 1
            && !e.closest('.close-up, .photo-frame, .table, .skip, .map, pre')).map(e => e.tagName + '.' + e.className);
        return document.documentElement.scrollWidth > w ? ['page is ' + document.documentElement.scrollWidth, ...out] : out; }""")
    if wide:
        problems.append(f"{name}: sticks out sideways: {wide[:4]}")


def settled(page: Page) -> None:
    page.wait_for_load_state("networkidle")
    expect(page.locator(".wait")).to_have_count(0)


FLOWS: list[Callable[[BrowserContext, Page], None]] = []


def flow(f: Callable[[BrowserContext, Page], None]) -> Callable[[BrowserContext, Page], None]:
    FLOWS.append(f)
    return f


def shot(page: Page, name: str, full: bool = False) -> None:
    fits(page, name)
    page.screenshot(path=where["folder"] / f"flow-{name}.png", full_page=full)


def start(page: Page, mode: str = "normal") -> None:
    fake(f"/{mode}", "POST")
    page.goto(BASE + "/help")
    if mode == "bot_check":  # otherwise people start straight on the first number
        page.get_by_role("button", name="Start").click()


def ready(page: Page) -> None:
    """The next number is on the page, and takes taps and keys."""
    expect(page.locator(".close-up").first).to_be_visible()
    expect(page.locator("#work")).not_to_have_attribute("data-still", re.compile(".*"))


def send(page: Page, answer: str, thanks: str = "Level 1: Bronze!") -> None:
    """Type one answer and send it. The next number and the thanks come by themselves."""
    ready(page)
    page.locator("#answer").fill(answer)
    page.get_by_role("button", name="Submit").first.click()
    expect(page.locator(".sign")).to_contain_text(thanks)
    ready(page)


def give_reason(page: Page, button: str) -> None:
    page.get_by_label("Reason (everyone will see this)").fill("Trying the page with made-up data")
    page.get_by_role("dialog").get_by_role("button", name=button, exact=True).click()
