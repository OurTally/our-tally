"""The volunteer leaderboard, and the questions."""
from browser import BASE, fake, flow, ready, send, shot, start
from playwright.sync_api import BrowserContext, Page, expect


@flow
def choose_a_name(_: BrowserContext, page: Page) -> None:
    page.goto(BASE + "/leaderboard")
    expect(page.locator(".leaders > li")).to_have_count(10)
    expect(page.get_by_text("Read one number first.")).to_be_visible()  # a new phone has nothing to show yet
    shot(page, "leaders-new", True)
    start(page)
    send(page, "12")
    page.goto(BASE + "/leaderboard")
    name = page.get_by_label("Your name on the leaderboard")
    for bad, why in (("x", "Use 2 to 20 letters"), ("Kahawa", "Someone else has this name.")):
        name.fill(bad)
        page.get_by_role("button", name="Show my name").click()
        expect(page.get_by_text(why)).to_be_visible()
    name.fill("<b>Me</b>")
    page.get_by_role("button", name="Show my name").click()
    expect(page.locator(".mine")).to_contain_text("<b>Me</b> (you)")  # shown as text, not as HTML
    shot(page, "leaders-joined", True)
    page.get_by_role("button", name="Take my name off").click()
    expect(page.locator(".mine")).to_have_count(0)


@flow
def report_a_name(_: BrowserContext, page: Page) -> None:
    page.goto(BASE + "/leaderboard")
    page.locator(".leaders summary", has_text="Kahawa").click()
    page.get_by_role("button", name="Report this name").click()
    expect(page.get_by_text("Thank you. A reviewer will look at this name.")).to_be_visible()
    assert fake()["reports"][-1] == "nam_3"


@flow
def struck_off(_: BrowserContext, page: Page) -> None:
    """Said once, and the points on the phone start again."""
    start(page)
    send(page, "12")
    fake("/struck", "POST")
    page.locator("#answer").fill("13")
    page.keyboard.press("Enter")
    expect(page.get_by_text("Your points start again from zero.")).to_be_visible()
    shot(page, "struck-off")
    expect(page.locator(".standing")).to_have_count(0)
    page.reload()
    ready(page)
    expect(page.get_by_text("Your points start again from zero.")).to_have_count(0)


@flow
def questions(_: BrowserContext, page: Page) -> None:
    """Explanations are on one page. A link to a question opens its answer."""
    page.goto(BASE + "/faq")
    expect(page.locator("details[open] summary")).to_have_text(['What does "tallied" mean?'])
    page.goto(BASE + "/form/frm_1")
    page.goto(BASE + "/faq#waiting")
    expect(page.get_by_text("its votes are not in the tally yet")).to_be_visible()
    page.locator(".faq > details").evaluate_all("(all) => all.forEach((d) => { d.open = true; })")
    shot(page, "questions", True)
    page.locator(".foot").get_by_role("link", name="Downloads").click()
    expect(page.get_by_role("link", name="All results (JSON)")).to_be_visible()
    expect(page.locator("#csv li").first).to_be_visible()
    shot(page, "downloads", True)


@flow
def own_number_at_once(_: BrowserContext, page: Page) -> None:
    """The server counts once an hour. A person's own row shows what this phone sent, at the place that gives it."""
    others = [{"id": f"nam_{i}", "place": i, "name": name, "level": 1, "count": n} for i, (name, n) in enumerate((("Kahawa", 40), ("Tea Time", 20), ("Zero", 0)), 1)]
    you = {"id": "nam_you", "place": 4, "name": "Night Owl", "level": 0, "count": 0}
    board = {"numbers_read": {"this_week": 60, "all_time": 60}, "counted_to": "2027-08-11T06:00:00Z", "top": [*others, you], "you": you, "can_choose_name": True}
    page.route("**/leaders", lambda route: route.fulfill(json=board))
    page.goto(BASE + "/leaderboard")
    for sent, place, listed in ((26, "2", 3), (41, "1", 3), (1, "3", 3)):
        page.evaluate("n => localStorage.setItem('sent', String(n))", sent)
        page.reload()
        expect(page.locator(".mine")).to_contain_text("Night Owl (you)")
        assert page.locator(".mine .nth").inner_text() == place and page.locator(".mine b").inner_text() == str(sent)
        expect(page.locator(".leaders > li")).to_have_count(listed)  # nobody with 0
        assert page.locator(".leaders .nth").all_inner_texts() == ["1", "2", "3"]
        expect(page.get_by_label("Level 0")).to_have_count(0)
    shot(page, "leaders-own", True)
    board["top"] = [you]
    page.reload()
    expect(page.get_by_text("You are the first name here.")).to_be_visible()
    expect(page.locator(".leaders > li")).to_have_count(1)
    board.update(top=[], you=None)
    page.reload()
    expect(page.get_by_text("No names yet. Yours can be the first.")).to_be_visible()
