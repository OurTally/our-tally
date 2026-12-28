"""An open results page follows the tally by itself, and the person reading it is not disturbed."""
import json

from browser import BASE, flow
from playwright.sync_api import BrowserContext, Page, Route, expect


@flow
def results_follow(context: BrowserContext, _: Page) -> None:
    assert context.browser
    own = context.browser.new_context(viewport={"width": 360, "height": 640}, has_touch=True, is_mobile=True, service_workers="block")
    page, votes = own.new_page(), {"candidate_1": 400, "candidate_2": 300}

    def result(route: Route) -> None:
        found = route.fetch().json()
        found["candidates"] = [{**c, "people_confirmed": None, "ai_agreed": votes.get(c["candidate"], 5)} for c in found["candidates"]]
        route.fulfill(json=found)

    def later(minutes: int) -> None:
        for _ in range(minutes * 3):  # in small steps, or a request looks half a minute old before it is answered
            page.clock.run_for(20000)
            page.wait_for_timeout(60)

    page.route("**/results?*", result)
    page.clock.install()
    page.goto(BASE + "/")
    headline, second = page.locator(".headline"), page.locator(".all tbody tr").nth(1)
    expect(headline).to_contain_text("leads by 100 votes")
    page.locator(".turnout summary").tap()
    second.evaluate("(row) => scrollTo(0, row.offsetTop + row.offsetParent.offsetTop - 300)")
    page.wait_for_timeout(200)
    before = second.bounding_box()  # what the person is reading
    votes["candidate_2"] = 450
    later(3)
    expect(headline).to_contain_text("leads by 50 votes")
    expect(page.locator(".two .hide-text")).to_have_text(["450 votes", "400 votes"])
    expect(page.locator(".all tbody td").first).to_have_text("450")
    expect(page.locator(".turnout")).to_have_attribute("open", "")
    after = second.bounding_box()  # what the person is reading
    assert before and after and abs(before["y"] - after["y"]) < 2, (before, after)
    page.get_by_role("button", name="Ballot order").tap()
    votes["candidate_1"] = 999
    page.reload()  # the newest numbers at once, in the order the person chose
    expect(headline).to_contain_text("leads by 549 votes")
    expect(page.get_by_role("button", name="Ballot order")).to_have_attribute("aria-pressed", "true")
    own.close()


@flow
def results_stream(context: BrowserContext, _: Page) -> None:
    """The server says that there are newer results: the page asks for them within seconds."""
    page, asked = context.new_page(), []

    def result(route: Route) -> None:
        asked.append(route.request.url)
        found = route.fetch().json()
        found["candidates"] = [{**c, "people_confirmed": None, "ai_agreed": 1_000_000 * len(asked)} for c in found["candidates"][:1]] + found["candidates"][1:]
        route.fulfill(json={**found, "number": 7 if "&v=7" in route.request.url else 6})

    page.route("**/results?*", result)
    page.route("**/results/stream?*", lambda route: route.fulfill(
        content_type="text/event-stream", body='event: changed\ndata: {"seat": 1, "number": 7, "spread": 1}\n\n'))
    page.goto(BASE + "/")
    expect(page.locator(".all tbody")).to_contain_text("2,000,000", timeout=15000)  # the stream ends at once here, so a little later than usual
    assert len(asked) == 2 and "&v=7" in asked[1], asked
    page.close()


@flow
def results_in_the_stream(context: BrowserContext, _: Page) -> None:
    """The newer results come with the message: the page shows them and asks for nothing."""
    page, asked = context.new_page(), []
    found = page.request.get(BASE + "/results?election=example-2027&seat=1").json()
    newer = {**found, "number": 7, "candidates": [{**found["candidates"][0], "people_confirmed": None, "ai_agreed": 7_654_321}, *found["candidates"][1:]]}
    page.on("request", lambda r: asked.append(r.url) if "/results?" in r.url else None)
    page.route("**/results/stream?*", lambda route: route.fulfill(content_type="text/event-stream", body="".join(
        f"event: changed\ndata: {json.dumps(x)}\n\n" for x in ({"seat": 1, "number": 0, "spread": 1}, {"seat": 1, "number": 7, "spread": 1, "results": newer}))))
    page.goto(BASE + "/")
    expect(page.locator(".all tbody")).to_contain_text("7,654,321", timeout=15000)
    assert len(asked) == 1, asked
    page.close()
