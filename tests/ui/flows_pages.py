"""Getting around: one menu on every page, unknown addresses, going back, and the map."""
from browser import BASE, flow, settled, shot
from playwright.sync_api import BrowserContext, Page, Route, expect

PAGES = {"/": "Results", "/station/12": "Find your polling station", "/form/frm_1": "Find your polling station", "/compare/frm_b": "Find your polling station",
         "/find": "Find your polling station", "/help": "Help us tally", "/leaderboard": "Volunteer leaderboard", "/faq": "FAQ", "/corrections": None, "/no/such/page": None}


@flow
def same_menu_everywhere(_: BrowserContext, page: Page) -> None:
    menu = []
    for at, now in PAGES.items():
        page.goto(BASE + at)
        for nav in page.locator("header nav").all():
            if at != "/":  # there the links carry the election and the seat
                menu.append(nav.locator("a").evaluate_all("(all) => all.map((a) => [a.textContent, a.getAttribute('href')])"))
            assert nav.locator("[aria-current='page']").all_text_contents() == ([now] if now else []), at
        expect(page.locator(".foot .links a")).to_have_text(["FAQ", "Corrections", "Downloads", "Reviewers"])
        assert page.locator("a.brand").get_attribute("href") == "/"
    assert all(entries == menu[0] for entries in menu), menu
    for _name, href in menu[0]:
        if href.startswith(("/choose", "/by-elections")):
            continue  # tests/test_menu.py: these need the database
        assert page.request.get(BASE + href.split("#")[0]).ok, href


@flow
def unknown_page(_: BrowserContext, page: Page) -> None:
    reply = page.goto(BASE + "/no/such/page")
    assert reply and reply.status == 404
    expect(page.get_by_role("heading", name="Page not found")).to_be_visible()
    shot(page, "missing", True)
    page.locator("main").get_by_role("link", name="Find your polling station").click()
    expect(page.get_by_label("Find your polling station")).to_be_visible()


@flow
def choose_down_to_a_place(_: BrowserContext, page: Page) -> None:
    """Without typing: county, constituency, ward, polling station. Another one is a tap away, and drafts are not shown."""
    page.goto(BASE + "/")
    expect(page.locator("main").get_by_role("link", name="Find your polling station")).to_have_count(0)  # it is in the menu
    page.goto(BASE + "/find")
    for name in ("Mfano", "Mfano North", "Kijiji"):
        page.locator("#choose .rows").get_by_role("link", name=name).first.click()
    expect(page.get_by_role("heading", name="Polling stations in Kijiji")).to_be_visible()
    shot(page, "find-ward", True)
    for area in ("ward", "constituency", "county"):  # one step back at a time
        page.get_by_role("link", name=f"Choose another {area}").click()
    expect(page.get_by_role("heading", name="Choose a county")).to_be_visible()
    page.goto(BASE + "/find?election=draft-28")
    expect(page.get_by_role("heading", name="Choose a county")).to_be_visible()
    page.goto(BASE + "/downloads")
    expect(page.locator("#csv li").first).to_be_visible()
    expect(page.get_by_text("Draft")).to_have_count(0)


@flow
def back_through_every_level(_: BrowserContext, page: Page) -> None:
    page.goto(BASE + "/")
    steps = []
    for name in ("Mfano", "Mfano North", "Kijiji"):
        steps.append(page.url)
        page.locator("#places .areas").get_by_role("link", name=name).first.click()
        expect(page.locator(".trail b")).to_have_text(name)
    steps.append(page.url)
    page.goto(BASE + "/form/frm_1")
    expect(page.get_by_role("heading", name="Example Secondary School")).to_be_visible()
    for url in reversed(steps):
        page.go_back()
        expect(page).to_have_url(url)
        expect(page.locator("#places h2")).to_have_count(0 if url == steps[-1] else 1)


# The pretend places are not in Kenya, so for the map they get the codes and names of real ones.
COUNTIES = {"901": ("004", "Tana River"), "902": ("047", "Nairobi City")}
CONSTITUENCIES = {"901": ("018", "Garsen"), "902": ("019", "Galole")}

LEADS = "{}: Achieng Rosemary Naliaka (ODM) leads by 120 votes. 8 of 12 forms tallied"


@flow
def the_map(_: BrowserContext, page: Page) -> None:
    def real(route: Route) -> None:
        reply = route.fetch().json()
        for area in reply.get("items") or reply["places"]:
            if len(area["code"]) == 3:
                area["code"], area["name"] = (COUNTIES if area["id"] < 4 else CONSTITUENCIES)[area["code"]]
        route.fulfill(json=reply)

    page.route("**/areas?*", real)
    page.route("**/leaders?*", real)
    asked: list[str] = []
    page.on("request", lambda r: asked.append(r.url))
    page.goto(BASE)
    expect(page.locator("#places .areas a")).to_have_count(2)
    small = bool(page.viewport_size and page.viewport_size["width"] < 1000)
    settled(page)
    assert any("/map/data/" in url for url in asked) != small  # on a phone the map waits until the person comes near
    box = page.locator("#map").bounding_box()
    page.locator("#map").scroll_into_view_if_needed()
    place = page.locator(".map").get_by_label(LEADS.format("Tana River"))
    expect(place).to_be_visible()
    expect(page.locator(".map a")).to_have_count(47)
    after = page.locator("#map").bounding_box()
    assert box and after and abs(box["height"] - after["height"]) < 110  # its space was kept, all but some lines of the key: nobody knows how many parties lead
    votes, drawn = page.locator("#candidates").bounding_box(), page.locator("#map").bounding_box()
    assert votes and drawn
    if page.viewport_size and page.viewport_size["width"] > 1000:  # wide: the map stands beside the candidates
        assert drawn["x"] > votes["x"] + votes["width"] and abs(drawn["y"] - votes["y"]) < 160  # below its title
    else:
        assert drawn["y"] > votes["y"] + votes["height"]
    place.focus()
    expect(page.locator(".near")).to_have_text(LEADS.format("Tana River"))
    shot(page, "map-kenya", True)
    page.keyboard.press("Enter")
    expect(page.locator(".trail b")).to_have_text("Tana River")
    page.locator("#map").scroll_into_view_if_needed()
    expect(page.locator(".map").get_by_label(LEADS.format("Garsen"))).to_be_visible()
    shot(page, "map-county", True)
    page.locator("#places .areas").get_by_role("link", name="Garsen").click()
    page.locator("#map").scroll_into_view_if_needed()
    expect(page.locator(".map")).to_be_visible()
    shot(page, "map-constituency", True)
    page.unroute("**/areas?*")
    page.unroute("**/leaders?*")
    page.goto(BASE)  # places the map does not know: the list alone
    expect(page.locator("#places .areas a")).to_have_count(2)
    page.locator("#places .areas a").last.scroll_into_view_if_needed()
    expect(page.locator(".map")).to_have_count(0)
    expect(page.locator("#map")).to_be_hidden()


EDGES = """() => {
    const box = (e) => { const r = document.createRange(); r.selectNodeContents(e); return r.getBoundingClientRect(); };
    const all = (what) => [...document.querySelectorAll(what)].filter((e) => e.offsetParent && box(e).width);
    const left = [...all('a.brand, .foot p:first-child, main h1:not(.hide-text), main .rows > li > a b, main .rows > li summary b'),
        ...all('main h2').filter((e) => !e.closest('.totals, .form-grid'))]
        .filter((e) => !(innerWidth >= 1000 && document.querySelector('#candidates > table') && e.closest('.progress, .places'))) // the right column of a results page
        .map((e) => [e.textContent.trim().slice(0, 30) || 'logo', Math.round(box(e).left)]);
    const grid = document.querySelector('main .rows:not(.streams)'), second = grid ? grid.getBoundingClientRect().left + grid.clientWidth / 2 : 1e9; // on a wide screen some lists have two columns
    const right = all('main .rows > li > a > .status, main .rows > li > details > summary > .status').map((e) => [e.textContent, Math.round(box(e).right)]);
    return {left: left.filter(([, x]) => x < second), right, second};}"""


@flow
def one_left_edge(_: BrowserContext, page: Page) -> None:
    """The logo, headings, lists and footer start on one line, and in a list all the words end on one line."""
    for at in ("/", "/2027/mca/mfano/mfano-north/kijiji", "/find", "/find?q=s", "/find?election=example-2027&at=2.4.6", "/station/12", "/form/frm_1",
               "/compare/frm_b", "/help", "/leaderboard", "/faq", "/corrections", "/no/such/page"):
        page.goto(BASE + at)
        settled(page)
        edges = page.evaluate(EDGES)
        starts = {x for _what, x in edges["left"]}
        assert max(starts) - min(starts) <= 1, (at, edges["left"])
        middle = edges["second"]
        for column in ([x for _what, x in edges["right"] if x < middle], [x for _what, x in edges["right"] if x >= middle]):
            assert not column or max(column) - min(column) <= 1, (at, edges["right"])


@flow
def parties_by_seats(_: BrowserContext, page: Page) -> None:
    page.goto(BASE + "/2027/mp")
    table = page.locator("table.parties")
    expect(table.locator("tbody tr")).to_have_text(["Orange Democratic Movement (ODM)11", "Independent candidates12"])
    expect(page.get_by_text("Votes tallied in 2 of 2 seats")).to_be_visible()
    expect(table.locator("img")).to_have_count(1)
    shot(page, "parties", True)


@flow
def parties_from_the_menu(_: BrowserContext, page: Page) -> None:
    page.goto(BASE + "/2027/mp")
    if page.locator(".menu > summary").is_visible():
        page.locator(".menu > summary").click()
    page.locator("header nav:visible").get_by_role("link", name="Parties", exact=True).click()
    expect(page.locator(".by-seat tbody th")).to_have_text(["Orange Democratic Movement (ODM)", "Independent candidates"])
    expect(page.locator("header nav [aria-current=page]")).to_have_text(["Parties", "Parties"])
    expect(page.get_by_text("Votes tallied in 2 of 3 seats")).to_be_visible()
    expect(page.locator(".by-seat td[data-seat=MCA]")).to_have_text(["–", "–"])  # no votes there yet, which is not 0
    shot(page, "parties-all", True)
    page.locator(".by-seat").get_by_role("link", name="Orange Democratic Movement").click()
    expect(page.get_by_role("heading", name="Orange Democratic Movement")).to_be_visible()
    expect(page.locator("#parties table tbody tr")).to_have_text(["President1075.0%", "MP1155.0%", "MCA–––"])


@flow
def a_party_by_region(_: BrowserContext, page: Page) -> None:
    page.goto(BASE + "/2027/parties/odm")
    regions = page.locator(".regions > li")
    expect(regions.locator("summary")).to_have_text(["Coast1 of 2"])  # it opens at the MPs
    page.locator(".orders").get_by_role("button", name="President").click()
    expect(regions.locator("summary")).to_have_count(2)
    regions.last.locator("summary").click()
    county = regions.last.get_by_role("link", name="Mlima Mrefu")
    expect(county).to_be_visible()
    expect(regions.first.get_by_role("link")).to_have_count(0)  # closed
    shot(page, "party-regions", True)
    assert county.get_attribute("href") == "/2027/president/mlima-mrefu"
