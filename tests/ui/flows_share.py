"""Sharing results, the picture for a WhatsApp Status, and the count of opened links."""
from typing import Any
from urllib.parse import unquote

from browser import BASE, fake, flow, ready, shot
from playwright.sync_api import BrowserContext, Page, expect


def counted(page: Page, was: int) -> list[Any]:
    page.wait_for_timeout(300)  # the page never waits for this request
    return list(fake()["shared"][was:])


@flow
def share_results(_: BrowserContext, page: Page) -> None:
    """Only for people who read a number. How much is tallied and when, never who is ahead."""
    fake("/normal", "POST")
    page.goto(BASE + "/")
    expect(page.locator(".progress")).to_be_visible()
    expect(page.locator(".share")).to_have_count(0)
    page.evaluate("localStorage.setItem('sent', '3')")
    page.reload()
    link = page.get_by_role("link", name="WhatsApp")
    expect(link).to_be_visible()
    message = unquote(link.get_attribute("href") or "").removeprefix("https://wa.me/?text=")
    assert message == ("Kenya, President: 8 of 12 forms tallied on 11 August 2027 at 09:12. A volunteer tally of Kenya's 2027 general election, "
                       f"not official. Help us finish: {BASE}/2027/president?shared"), message
    page.locator("#share").scroll_into_view_if_needed()
    shot(page, "share-results")
    sms = page.get_by_role("link", name="SMS")
    if sms.count():
        text = unquote(sms.get_attribute("href") or "").split("body=")[-1]
        assert len(text) <= 160 and "8 of 12 forms tallied, 11 August 2027 at 09:12. Not official." in text, text
    page.locator(".areas a").first.click()
    expect(page.get_by_role("link", name="WhatsApp")).to_be_visible()
    address = unquote(page.get_by_role("link", name="WhatsApp").get_attribute("href") or "").split(" ")[-1]
    name = page.locator(".trail b").inner_text()
    page.goto(address)
    expect(page.locator(".trail b")).to_have_text(name)  # the link opens the same place


@flow
def shared_links_are_counted(_: BrowserContext, page: Page) -> None:
    """Once per phone and day, and the first number once. Pages that nobody shared count nothing."""
    fake("/normal", "POST")
    was = len(fake()["shared"])
    for path in ("/", "/help", "/help?level=99"):
        page.goto(BASE + path)
        page.wait_for_load_state("networkidle")
    assert counted(page, was) == []
    for _i in range(2):
        page.goto(BASE + "/help?level=7")
        expect(page.locator(".close-up")).to_be_visible()
    assert counted(page, was) == [{"kind": "level", "step": "opened"}]
    page.wait_for_load_state("networkidle")
    for _i in range(2):
        ready(page)
        page.locator("#answer").fill("12")
        page.get_by_role("button", name="Submit").first.click()
        expect(page.locator("#answer")).to_have_value("")
        page.wait_for_load_state("networkidle")
    assert counted(page, was) == [{"kind": "level", "step": "opened"}, {"kind": "level", "step": "started"}]


@flow
def status_picture(_: BrowserContext, page: Page) -> None:
    fake("/normal", "POST")
    page.goto(BASE + "/leaderboard")
    page.evaluate("localStorage.setItem('sent', '79')")
    page.reload()
    with page.expect_download() as saved:
        page.get_by_role("button", name="Status").click()
    assert saved.value.suggested_filename == "level-10.png"
    head = saved.value.path().read_bytes()[:24]
    assert (int.from_bytes(head[16:20]), int.from_bytes(head[20:24])) == (1080, 1920)
