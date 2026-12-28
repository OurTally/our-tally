"""Where a candidate's votes are, and the polling stations of a ward: also while the results change under a person's thumb."""
import json
import re
from typing import Any

from browser import BASE, fake, flow
from playwright.sync_api import BrowserContext, Page, Route, expect

WARD = BASE + "/2027/president/mfano/mfano-north/kijiji"
AREA = BASE + "/2027/president/mfano"


def number(text: str) -> int:
    return int(re.sub(r"\D", "", text))


def adds_up(page: Page, who: int = 0) -> None:
    """The places below a candidate add up to the number beside the name."""
    row = page.locator("tr", has=page.locator("[data-candidate]")).nth(who)
    below = page.locator(".spread li a > span:first-of-type").all_inner_texts()
    assert sum(map(number, below)) == number(row.locator("td").first.inner_text()) > 0


class Live:
    """The results as they come in: `plus` votes more for one candidate at the first polling station."""

    def __init__(self, page: Page) -> None:
        self.plus, self.asked = 0, 0
        self.hold: list[Route] | None = None
        page.route(re.compile(r"/results(/spread)?\?"), self.answer)

    def answer(self, route: Route) -> None:
        if self.hold is not None and "/spread" not in route.request.url:
            self.hold.append(route)
            return
        self.asked += "/spread" in route.request.url
        reply = route.fetch().json()
        result = reply.get("result", reply)
        result["candidates"][3]["ai_agreed"] += self.plus
        if "items" in reply:
            next(x for x in reply["items"] if x["votes"])["votes"]["candidate_4"] += self.plus
        route.fulfill(status=200, content_type="application/json", body=json.dumps(reply))


def refresh(page: Page) -> None:
    """As if the page stood open for more than a minute."""
    page.evaluate("() => { const real = Date.now; Date.now = () => real() + 120000; dispatchEvent(new Event('online')); }")


@flow
def spread_of_a_candidate(_: BrowserContext, page: Page) -> None:
    fake("/normal", "POST")
    page.goto(AREA)
    name = page.locator("[data-candidate]").first
    name.focus()
    page.keyboard.press("Enter")
    expect(name).to_have_attribute("aria-expanded", "true")
    expect(page.locator(".spread li")).to_have_count(2)
    adds_up(page)
    page.reload()  # it is still open, with its numbers
    expect(page.locator(".spread li")).to_have_count(2)
    page.locator("[data-candidate]").first.click()
    expect(page.locator(".spread")).to_have_count(0)


@flow
def spread_when_the_votes_change(_: BrowserContext, page: Page) -> None:
    """Another candidate leads after a refresh: the open one stays open, and names, rows and key change together."""
    fake("/normal", "POST")
    live = Live(page)
    page.goto(WARD)
    page.locator("[data-candidate='candidate_4']").click()
    expect(page.locator(".spread li").first).to_be_visible()
    page.locator(".in-ward").scroll_into_view_if_needed()
    expect(page.locator(".stations")).to_be_visible()
    assert page.locator(".key").inner_text().split() == ["Barasa", "Fondo", "Others"]
    assert live.asked == 1  # the tap and the list share one request
    page.locator("[data-candidate='candidate_4']").focus()
    live.plus = 5_000_000
    refresh(page)
    expect(page.locator(".key")).to_contain_text("Dahir", timeout=15000)
    assert page.locator("[data-candidate]").first.get_attribute("data-candidate") == "candidate_4"
    expect(page.locator("[data-candidate]").first).to_have_attribute("aria-expanded", "true")
    expect(page.locator("[data-candidate='candidate_4']")).to_be_focused()
    expect(page.locator(".stations li li .words").first).to_contain_text("Dahir")
    adds_up(page)


@flow
def spread_opened_during_a_refresh(_: BrowserContext, page: Page) -> None:
    """The refresh began first and ends last. It must not take the opened row away."""
    fake("/normal", "POST")
    live = Live(page)
    page.goto(AREA)
    expect(page.locator("[data-candidate]").first).to_be_visible()
    live.plus, live.hold = 5_000_000, []
    refresh(page)
    for _i in range(70):  # it asks within 5 seconds
        if not live.hold:
            page.wait_for_timeout(100)
    held, live.hold = live.hold, None
    page.locator("[data-candidate='candidate_4']").click()
    expect(page.locator(".spread li")).to_have_count(2)
    assert held
    for route in held:
        live.answer(route)
    page.wait_for_timeout(6000)
    expect(page.locator(".spread li")).to_have_count(2)
    adds_up(page)


@flow
def spread_that_fails(_: BrowserContext, page: Page) -> None:
    fake("/normal", "POST")
    page.goto(AREA)
    page.route("**/results/spread?*", lambda route: route.fulfill(status=503, body="{}"))
    page.locator("[data-candidate]").nth(1).click()
    again = page.locator(".spread").get_by_role("button", name="Try again")
    expect(again).to_be_visible()
    page.unroute("**/results/spread?*")
    again.click()
    expect(page.locator(".spread li")).to_have_count(2)
    adds_up(page, 1)


@flow
def polling_stations_of_a_ward(_: BrowserContext, page: Page) -> None:
    fake("/normal", "POST")
    page.goto(WARD)
    page.locator(".in-ward").scroll_into_view_if_needed()
    rows = page.locator(".stations li li")
    expect(rows).to_have_count(12)
    expect(rows.filter(has_text="Outstanding")).to_have_count(3)
    expect(rows.filter(has_text="Waiting to be tallied")).to_have_count(1)
    assert "Polling station 1 of 3" in rows.first.inner_text().replace("\xa0", " ")
    rows.first.locator("a").click()
    expect(page.get_by_role("heading", name="Example Secondary School")).to_be_visible()


@flow
def polling_stations_of_a_large_ward(_: BrowserContext, page: Page) -> None:
    """From 30 on, each place is closed and shows its sum."""
    def many(route: Route) -> None:
        reply = route.fetch().json()
        some = [x for x in reply["items"] if x["votes"]][:3]
        reply["items"] = [{**x, "id": 100 * p + n, "name": f"School {p}", "place": p, "stream": n + 1, "votes": {**x["votes"], "candidate_2": 10 * (n + 1)}}
                          for p in range(10) for n, x in enumerate(some)]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(reply))

    fake("/normal", "POST")
    page.route("**/results/spread?*", many)
    page.goto(WARD)
    page.locator(".in-ward").scroll_into_view_if_needed()
    places: Any = page.locator(".stations details")
    expect(places).to_have_count(10)
    expect(places.first.locator("summary")).to_contain_text("Barasa 60")
    expect(places.first.locator("li").first).to_be_hidden()
    places.first.locator("summary").click()
    expect(places.first.locator("li").first).to_be_visible()
