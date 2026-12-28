"""The next number comes by itself: nothing moves, and no tap or key reaches a number that nobody has read."""
from browser import fake, flow, ready, send, start
from playwright.sync_api import BrowserContext, Page, Route, expect


@flow
def help_nothing_moves_between_numbers(_: BrowserContext, page: Page) -> None:
    """A tap that began on Submit must end on Submit. While the next photo is on its way the old number stays; then photo and
    box change together."""
    waiting: list[Route] = []
    for mode in ("normal", "outside", "detail"):
        start(page, mode)
        send(page, "11", "")
        button = page.locator("#work form button").first
        page.route("**/claims/*/image*", waiting.append)
        old, before = page.locator(".close-up img").get_attribute("src"), button.bounding_box()
        page.locator("#answer").fill("12")
        button.click()
        page.wait_for_timeout(600)
        assert button.bounding_box() == before and page.locator(".close-up img").get_attribute("src") == old
        waiting.pop().continue_()
        expect(page.locator(".close-up img")).not_to_have_attribute("src", old or "")
        page.wait_for_timeout(500)
        assert button.bounding_box() == before, (mode, before, button.bounding_box())
        page.unroute("**/claims/*/image*")


@flow
def help_a_second_tap_never_answers_the_next_number(_: BrowserContext, page: Page) -> None:
    """Double taps, slow fingers and keys for the number before: none of them reaches a number that nobody has read."""
    start(page)
    ready(page)
    count = len(fake()["answers"])
    submit, blank = page.get_by_role("button", name="Submit").first, page.get_by_role("button", name="No number")
    for n in range(1, 6):
        page.locator("#answer").fill(str(n))
        (submit.dblclick if n % 2 else page.locator("#answer").press)(*(() if n % 2 else ("Enter",)))
        for _i in range(6):  # taps all through the change and just after it
            page.evaluate("""() => { document.querySelector('#work .send button + button').click(); document.querySelector('#work .send .main').click(); }""")
            page.wait_for_timeout(30)
        ready(page)
        assert len(fake()["answers"]) == count + n
        expect(page.locator("#answer")).to_have_value("")
    blank.dblclick()
    ready(page)
    assert len(fake()["answers"]) == count + 6 and len({a["claim"] for a in fake()["answers"]}) == len(fake()["answers"])
    first = page.locator(".close-up img").get_attribute("src")
    page.locator("#answer").fill("7")
    page.keyboard.press("Enter")
    expect(page.locator(".close-up img")).not_to_have_attribute("src", first or "")
    for key in "4567":  # still typing for the number before
        page.keyboard.press(key)
        page.wait_for_timeout(200)
    ready(page)
    expect(page.locator("#answer")).to_have_value("")
    page.keyboard.type("89")
    page.keyboard.press("Enter")
    ready(page)
    assert fake()["answers"][-1]["as_written"] == "89"


@flow
def help_opened_again(_: BrowserContext, page: Page) -> None:
    """Another number each time, but someone who had begun to type goes on with the same one."""
    start(page)
    ready(page)
    seen = [page.locator(".close-up img").get_attribute("src")]
    for _i in range(3):
        page.reload()
        ready(page)
        expect(page.locator("#answer")).to_have_value("")
        seen.append(page.locator(".close-up img").get_attribute("src"))
    assert len(set(seen)) == 4, seen
    page.locator("#answer").fill("31")
    page.reload()
    ready(page)
    assert page.locator(".close-up img").get_attribute("src") == seen[-1]
    expect(page.locator("#answer")).to_have_value("31")


@flow
def help_on_a_full_phone(_: BrowserContext, page: Page) -> None:
    """Nothing can be saved, but the old values can still be read. The answer must go out all the same."""
    page.add_init_script("""const real = Storage.prototype.setItem;
        Storage.prototype.setItem = function (...x) { if (window.full) throw new DOMException("full", "QuotaExceededError"); return real.apply(this, x); };""")
    start(page)
    send(page, "11")
    page.evaluate("window.full = true")
    count = len(fake()["answers"])
    for n in ("12", "13"):
        send(page, n, "Thank you!")
    assert [a["as_written"] for a in fake()["answers"][count:]] == ["12", "13"]
    expect(page.locator(".standing")).to_contain_text("30 points")
    page.evaluate("window.full = false")
    send(page, "14", "Level 2!")
    assert page.evaluate("localStorage.getItem('sent')") == "4"


@flow
def help_forget_stops_a_waiting_answer(context: BrowserContext, page: Page) -> None:
    """After "Forget this phone" nothing thanks for an answer that was never sent. A phone the server does not know is told so."""
    start(page)
    ready(page)
    fake("/busy", "POST")
    page.locator("#answer").fill("55")
    page.get_by_role("button", name="Submit").first.click()
    expect(page.get_by_role("heading", name="Answer saved on your phone")).to_be_visible()
    count = len(fake()["answers"])
    context.clear_cookies()
    page.on("dialog", lambda d: d.accept())
    page.get_by_text("What we keep").click()
    page.get_by_role("button", name="Forget this phone").click()
    expect(page.get_by_text("We could not check whether your name is still on the leaderboard.")).to_be_visible()
    fake("/normal", "POST")
    page.evaluate("dispatchEvent(new Event('online'))")
    page.wait_for_timeout(1000)
    expect(page.locator(".sign")).to_have_count(0)
    expect(page.get_by_role("button", name="Start")).to_be_visible()
    assert len(fake()["answers"]) == count and page.evaluate("localStorage.getItem('sent')") is None
