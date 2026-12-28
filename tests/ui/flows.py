"""Results and places: who leads, choosing, and finding your polling station."""

from browser import BASE, flow, shot
from lead_cases import BLANKS, CASES, NAMES, SHARES
from playwright.sync_api import BrowserContext, Page, Route, expect


@flow
def choose_a_seat(_: BrowserContext, page: Page) -> None:
    page.goto(BASE + "/2027/president")
    if page.locator(".menu > summary").is_visible():
        page.locator(".menu > summary").click()
    page.locator("header .beside summary").locator("visible=true").click()
    shot(page, "home-choose")
    page.locator("header").get_by_role("link", name="Member of Parliament").locator("visible=true").click()
    expect(page.get_by_role("heading", name="Choose a county", level=1)).to_be_visible()
    page.get_by_role("link", name="Mfano").first.click()
    page.get_by_role("link", name="Mfano North").click()
    expect(page.locator(".headline", has_text="No forms yet")).to_be_visible()
    shot(page, "home-no-forms", True)
    page.get_by_role("navigation", name="Where you are").get_by_role("link", name="Mfano").click()
    expect(page.get_by_role("heading", name="Choose a constituency", level=1)).to_be_visible()


@flow
def who_leads(_: BrowserContext, page: Page) -> None:
    """The headline for each case. Rounding must never hide who leads or by how much."""
    result = page.request.get(BASE + "/results?election=example-2027&seat=1").json()
    votes: list[int] = []
    far = {"forms_total": 46229, "tallied": 23904, "confirmed": 1000, "waiting": 14431, "missing": 7894}

    def answer(route: Route) -> None:
        people = [{**c, "people_confirmed": v, "ai_agreed": None} for c, v in zip(result["candidates"], votes, strict=False)]
        route.fulfill(json={**result, "candidates": people, **far})

    page.route("**/results?*", answer)
    for given, title, shown in CASES:
        votes[:] = given
        page.goto(BASE)
        expect(page.locator(".headline")).to_contain_text(title)
        assert page.locator(".two .hide-text").all_inner_texts() == shown, given
        shot(page, f"lead-{'-'.join(map(str, given))}", True)
    expect(page.get_by_role("heading", name="51% of forms tallied")).to_be_visible()
    votes[:] = [9, 4]
    for tallied, missing, title in ((46228, 1, "99% of forms tallied"), (46229, 0, "All 46,229 forms tallied"), (0, 9, "0 of 46,229 forms tallied")):
        far |= {"tallied": tallied, "missing": missing, "waiting": 46229 - tallied - missing}
        page.goto(BASE)
        expect(page.get_by_role("heading", name=title)).to_be_visible()


@flow
def no_number_is_not_zero(_: BrowserContext, page: Page) -> None:
    result = page.request.get(BASE + "/results?election=example-2027&seat=1").json()
    votes: list[int | None] = []

    def answer(route: Route) -> None:
        people = [{**c, "name": name, "party": None, "people_confirmed": None, "ai_agreed": v, "stations_without_a_number": 0 if v is not None else 4}
                  for c, name, v in zip(result["candidates"], ("Achieng", "Barasa", "Chebet"), votes, strict=False)]
        route.fulfill(json={**result, "candidates": people})

    page.route("**/results?*", answer)
    for given, title, rows in BLANKS:
        votes[:] = given
        page.goto(BASE)
        expect(page.locator(".headline")).to_have_text(title)
        shown = [" ".join(row.split()) for row in page.locator(".all tbody tr").all_inner_texts()]
        for line, (name, _, rest) in zip(shown, (row.partition(" ") for row in rows), strict=True):
            assert line.startswith(name) and line.endswith(rest), (given, line)
        expect(page.locator(".line")).to_have_count(0 if given[1] is None and given[2] is None else 1)
        shot(page, f"blank-{given[0]}", True)


@flow
def what_the_leader_is_called(_: BrowserContext, page: Page) -> None:
    """The first name, and only as much more as it takes to tell candidates of the seat apart. The table has full names."""
    result = page.request.get(BASE + "/results?election=example-2027&seat=1").json()
    names: list[str] = []
    votes = [900, 700, 5]

    def answer(route: Route) -> None:
        people = [{**c, "name": n, "people_confirmed": v, "ai_agreed": None} for c, n, v in zip(result["candidates"], names, votes, strict=False)]
        route.fulfill(json={**result, "candidates": people})

    page.route("**/results?*", answer)
    for given, title, beside in NAMES:
        names[:] = given
        page.goto(BASE)
        expect(page.locator(".headline")).to_have_text(title + " by 200 votes")
        assert page.locator(".two .who").all_inner_texts() == beside, given
        table = " ".join(page.locator(".all tbody th").all_inner_texts())
        assert all(name in table for name in given), given
    votes[:] = [700, 700, 5]
    names[:] = ["Sammy Kamau Waweru", "Sammy Ouma", "Peter Kigwa"]
    page.goto(BASE)
    expect(page.locator(".headline")).to_have_text("Waweru and Ouma have 700 votes each")


@flow
def order_of_candidates(_: BrowserContext, page: Page) -> None:
    page.goto(BASE)
    names = page.locator(".all tbody th")
    expect(names).to_have_count(8)
    votes = [int(n.replace(",", "")) for n in page.locator(".all tbody td b").all_inner_texts()]
    assert votes == sorted(votes, reverse=True), votes
    page.get_by_role("button", name="Ballot order").click()
    expect(names.first).to_contain_text("Achieng")
    page.get_by_text("Turnout: 55%").click()
    expect(page.get_by_text("On 8 of 12 forms, 3,105 of 5,564 registered voters voted.")).to_be_visible()
    shot(page, "home-open", True)


@flow
def find_a_place(_: BrowserContext, page: Page) -> None:
    """People type part of a school's name. Back comes to the same list."""
    page.goto(BASE + "/faq")
    if page.locator(".menu > summary").is_visible():
        page.locator(".menu > summary").click()
    page.get_by_role("link", name="Find your polling station").locator("visible=true").click()
    box = page.get_by_label("Find your polling station")
    box.press_sequentially("soko", delay=40)
    place = page.locator("#found summary", has_text="Soko Social Hall")
    expect(place).to_contain_text("Kijiji ward, Mfano")
    expect(place).to_contain_text("registered voters")
    shot(page, "find-typing")
    place.click()
    shot(page, "find-streams")
    page.get_by_role("link", name="Stream 3 of 3").click()
    expect(page.get_by_role("heading", name="Soko Social Hall")).to_be_visible()
    page.go_back()
    expect(place).to_be_visible()
    box.fill("zzz")
    expect(page.get_by_text("No match found.")).to_be_visible()
    shot(page, "find-nothing")
    box.fill("")
    expect(page.get_by_text("No match found.")).to_have_count(0)


@flow
def find_in_every_open_election(_: BrowserContext, page: Page) -> None:
    """Two elections are open at once: a name is looked up in both, and each place says which election it is in."""
    both = page.request.get(BASE + "/elections").json()
    page.route("**/elections", lambda route: route.fulfill(json={**both, "items": [{**e, "status": "draft" if e["id"] == "draft-28" else "open"} for e in both["items"]]}))
    page.goto(BASE + "/find?q=soko")
    places = page.locator("#found summary", has_text="Soko Social Hall")
    expect(places).to_have_count(2)
    expect(places.nth(0)).to_contain_text("Example general election 2027")
    expect(places.nth(1)).to_contain_text("Kijiji by-election")
    shot(page, "find-two-elections")
    page.get_by_label("Find your polling station").fill("")
    page.locator("#choose").get_by_role("link", name="Kijiji by-election").click()
    expect(page.locator("#choose .others")).to_contain_text("Kijiji by-election. Other elections: Example general election 2027")
    shot(page, "find-choose-election")


@flow
def find_on_slow_data(_: BrowserContext, page: Page) -> None:
    """What people type before the page has loaded is kept, also when loading fails first."""
    held: list[Route] = []
    page.route("**/elections", held.append)
    page.goto(BASE + "/find")
    box, place = page.get_by_label("Find your polling station"), page.locator("#found summary", has_text="Soko Social Hall")
    box.press_sequentially("soko", delay=40)
    held.pop().abort()
    page.get_by_role("button", name="Try again").wait_for()
    page.unroute("**/elections")
    page.get_by_role("button", name="Try again").click()
    expect(place).to_be_visible()
    expect(box).to_have_value("soko")
    page.route("**/places?*", lambda route: route.abort())
    box.fill("kijiji")
    page.get_by_role("button", name="Try again").wait_for()
    page.unroute("**/places?*")
    page.get_by_role("button", name="Try again").click()
    expect(page.locator("#found summary", has_text="Kijiji Primary School")).to_be_visible()


@flow
def from_kenya_to_a_form(_: BrowserContext, page: Page) -> None:
    page.goto(BASE)
    for name in ("Mfano", "Mfano North", "Kijiji"):
        page.locator("#places").get_by_role("link", name=name).first.click()
    expect(page.locator(".trail b")).to_have_text("Kijiji")
    expect(page.locator("#candidates")).to_be_visible()
    expect(page.locator("#places h2")).to_have_text("Polling stations in Kijiji")
    page.goto(BASE + "/find")
    for name in ("Mfano", "Mfano North", "Kijiji"):
        page.locator("#choose .rows").get_by_role("link", name=name).first.click()
    page.locator("#choose").get_by_role("button", name="Show more").click()
    expect(page.locator("#choose .rows > li")).to_have_count(13)
    page.locator("#choose summary", has_text="Example Secondary School").click()
    page.locator("#choose").get_by_role("link", name="Stream 1 of 3").first.click()
    expect(page.get_by_role("heading", name="Example Secondary School")).to_be_visible()
    expect(page.get_by_text("Total left blank", exact=True)).to_be_visible()
    page.get_by_text("What changed", exact=True).click()
    expect(page.get_by_text("We changed 5,749 to 549.")).to_be_visible()
    page.get_by_text("See 2 numbers").click()
    shot(page, "history", True)
    page.locator(".sheet-photo").click()
    page.get_by_role("button", name="Bigger").click()
    shot(page, "photo")
    page.get_by_role("button", name="Close", exact=True).click()
    expect(page.locator("dialog")).to_have_count(0)  # closing takes the photo out of the history first
    page.go_back()
    expect(page.get_by_role("heading", name="Polling stations in Kijiji")).to_be_visible()
    assert "/find?" in page.url


@flow
def forms_tallied(_: BrowserContext, page: Page) -> None:
    """Tallied is what is in the tally, whoever read it. There is one column of votes."""
    page.goto(BASE)
    expect(page.get_by_role("heading", name="8 of 12 forms tallied")).to_be_visible()
    expect(page.locator(".progress")).to_contain_text("2 waiting to be tallied, 2 outstanding.")
    expect(page.locator(".all thead th")).to_have_text(["Candidate", "Votes", "Share"])
    votes = [int(n.replace(",", "")) for n in page.locator(".all tbody td b").all_inner_texts()]
    expect(page.locator(".all tfoot td").first).to_have_text(f"{sum(votes):,}")
    lead = page.locator("script[src$='home.js']").evaluate("(s) => s.src").replace("home.js", "lead.js")
    for n, everyone, said in SHARES:
        assert page.evaluate("async ([js, n, all]) => (await import(js)).share(n, all)", [lead, n, everyone]) == said, n
    expect(page.locator(".number.hollow, .key")).to_have_count(0)
    shot(page, "home-tallied", True)
