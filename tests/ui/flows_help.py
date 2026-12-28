"""Reading numbers for the tally."""

from browser import BASE, fake, flow, ready, send, shot, start
from playwright.sync_api import BrowserContext, Dialog, Page, expect


@flow
def help_and_answer(_: BrowserContext, page: Page) -> None:
    start(page)
    expect(page.get_by_role("heading", name="What number do you see?")).to_be_visible()
    ready(page)
    assert not any(word in page.content() for word in ("Candidate ", "Achieng", "Barasa"))  # a name could sway the person who reads
    shot(page, "help-number")
    page.get_by_role("button", name="Submit").first.click()
    expect(page.get_by_text("Type digits only")).to_be_visible()
    page.locator("#answer").fill("12a")
    page.keyboard.press("Enter")
    expect(page.get_by_text("Type digits only")).to_be_visible()
    count = len(fake()["answers"])
    send(page, "- 045")
    shot(page, "help-thanks")
    assert len(fake()["answers"]) == count + 1  # "12a" was never sent
    assert {k: fake()["answers"][-1][k] for k in ("mark", "as_written")} == {"mark": "written", "as_written": "045"}
    page.locator("#answer").fill("12")
    page.keyboard.press("Enter")
    expect(page.locator(".standing")).to_contain_text("20 points")
    assert fake()["answers"][-1]["as_written"] == "12"
    ready(page)
    expect(page.locator("#answer")).to_have_value("")
    expect(page.locator("#answer")).to_be_focused()
    page.locator("#work summary", has_text="I can't read it").click()
    shot(page, "help-cannot", True)
    expect(page.locator("#work details").get_by_text("No number")).to_have_count(0)
    page.locator("#answer").fill("0")
    page.get_by_role("button", name="No number").click()  # a typed number and "No number" never go out together
    expect(page.get_by_text("Delete what you typed first.")).to_be_visible()
    assert len(fake()["answers"]) == count + 2
    page.locator("#answer").fill("")
    page.get_by_role("button", name="No number").click()
    expect(page.locator(".standing")).to_contain_text("30 points")
    assert fake()["answers"][-1]["mark"] == "blank" and fake()["answers"][-1]["as_written"] == ""
    ready(page)
    page.locator(".close-up").click()
    shot(page, "help-bigger")
    page.get_by_role("button", name="Close", exact=True).click()
    page.locator("#work summary", has_text="I can't read it").click()
    page.get_by_role("button", name="See the whole form").click()
    shot(page, "help-whole-form")
    page.get_by_role("button", name="Close", exact=True).click()
    page.locator("#work summary", has_text="I can't read it").click()  # Skip is in sight without it
    before = fake()["skips"]
    page.get_by_role("button", name="Skip").click()
    ready(page)
    page.wait_for_timeout(500)
    assert fake()["skips"] == before + 1


@flow
def help_something_is_wrong(_: BrowserContext, page: Page) -> None:
    start(page)
    ready(page)
    first = page.locator(".close-up img").first.get_attribute("src")
    page.locator("#work summary", has_text="I can't read it").click()
    page.get_by_text("Report a mistake", exact=True).first.click()
    expect(page.get_by_label("Wrong row")).to_have_count(0)  # without a name there is nothing to compare
    page.get_by_label("Number cut off or blurred").check()
    shot(page, "help-wrong", True)
    page.get_by_role("button", name="Submit").last.click()
    expect(page.locator(".sign")).to_have_text("Thank you. Here is another number.")
    ready(page)
    assert fake()["flags"][-1] == "bad_close_up" and page.locator(".close-up img").first.get_attribute("src") != first


@flow
def help_offline(context: BrowserContext, page: Page) -> None:
    start(page)
    ready(page)
    page.locator("#answer").fill("77")
    context.set_offline(True)
    page.get_by_role("button", name="Submit").first.click()
    expect(page.get_by_role("heading", name="Answer saved on your phone")).to_be_visible()
    shot(page, "help-offline")
    context.set_offline(False)
    expect(page.locator(".sign")).to_contain_text("Level 1: Bronze!")
    assert fake()["answers"][-1]["as_written"] == "77"
    count = len(fake()["answers"])
    ready(page)
    page.locator("#answer").fill("88")
    context.set_offline(True)
    page.get_by_role("button", name="Submit").first.click()
    expect(page.get_by_role("heading", name="Answer saved on your phone")).to_be_visible()
    page.goto("about:blank")
    context.set_offline(False)
    page.goto(BASE + "/help")  # closed and opened again: still sent, and only once
    expect(page.locator(".standing")).to_contain_text("20 points")
    assert len(fake()["answers"]) == count + 1


@flow
def help_expired(_: BrowserContext, page: Page) -> None:
    start(page, "expired")
    ready(page)
    page.locator("#answer").fill("5")
    page.get_by_role("button", name="Submit").first.click()
    expect(page.locator(".sign")).to_have_text("Time ran out. Here is another number.")
    start(page, "short")
    expect(page.get_by_role("heading", name="Time ran out")).to_be_visible(timeout=6000)
    shot(page, "help-too-long")


@flow
def help_no_task(_: BrowserContext, page: Page) -> None:
    start(page, "no_task")
    expect(page.get_by_role("heading", name="All done. Thank you!")).to_be_visible()
    expect(page.get_by_text("People on your network")).to_have_count(0)
    start(page, "nearby")
    expect(page.get_by_text("People on your network have answered the numbers we have now.")).to_be_visible()
    shot(page, "help-no-task")


@flow
def help_too_many(_: BrowserContext, page: Page) -> None:
    start(page)
    ready(page)
    page.locator("#answer").fill("33")
    fake("/busy", "POST")
    page.locator("#work summary", has_text="I can't read it").click()
    page.get_by_role("button", name="Skip").click()
    expect(page.get_by_text("Try again in 7 minutes.")).to_be_visible()
    expect(page.locator("#answer")).to_have_value("33")  # what was typed is still there
    page.get_by_role("button", name="Submit").first.click()
    expect(page.get_by_role("heading", name="Answer saved on your phone")).to_be_visible()
    shot(page, "help-too-many")
    fake("/normal", "POST")
    page.get_by_role("button", name="Try again").click()
    expect(page.locator(".sign")).to_contain_text("Level 1: Bronze!")
    assert fake()["answers"][-1]["as_written"] == "33"


@flow
def help_whole_form(_: BrowserContext, page: Page) -> None:
    start(page, "whole")
    expect(page.get_by_role("heading", name="Read the whole form")).to_be_visible()
    ready(page)
    page.get_by_role("button", name="Submit all").click()
    expect(page.get_by_text("type the number or choose what you see")).to_be_visible()
    for box in page.locator(".entry input").all():
        box.fill("12")
    page.locator(".entry select").nth(8).select_option("blank")
    shot(page, "help-entry", True)
    page.get_by_role("button", name="Submit all").click()
    expect(page.locator(".sign")).to_contain_text("Level 1: Bronze!")
    fields = fake()["answers"][-1]["fields"]
    assert len(fields) == 14 and fields["total"] == {"mark": "blank", "as_written": ""} and fields["valid"]["as_written"] == "12"


def inside_its_frame(page: Page) -> None:
    """A digit outside the frame would be read as a smaller number. The picture is whole, and not stretched."""
    expect(page.locator(".box img")).to_have_js_property("complete", True)
    page.wait_for_timeout(300)
    seen = page.locator(".box img").evaluate("""(e) => {
        const r = e.getBoundingClientRect(), f = e.parentElement.getBoundingClientRect(), s = getComputedStyle(e);
        return {out: r.left < f.left - .5 || r.right > f.right + .5 || r.top < f.top - .5 || r.bottom > f.bottom + .5 || f.left < 0 || f.right > innerWidth,
            fit: s.objectFit, high: r.height};}""")
    assert not seen["out"] and seen["fit"] == "contain" and 110 <= seen["high"] <= 240.5, seen


def slides(page: Page) -> None:
    expect(page.locator(".slide img")).to_have_js_property("clientHeight", 240 if page.evaluate("innerWidth >= 1000") else 144)
    # it opens on the number, at the right end
    page.wait_for_function("""() => { const e = document.querySelector('.slide');
        return e.scrollWidth > e.clientWidth && e.scrollLeft + e.clientWidth >= e.scrollWidth - 1; }""")


@flow
def help_other_kinds(_: BrowserContext, page: Page) -> None:
    start(page)  # a small box, shown large and not stretched; the whole row is a tap away
    for width in (360, 768, 1280):
        page.set_viewport_size({"width": width, "height": 740})
        page.goto(BASE + "/help")
        ready(page)
        inside_its_frame(page)
    page.get_by_role("button", name="See the whole row").click()
    slides(page)
    start(page, "outside")  # the number is outside its box: the picture is the whole row
    slides(page)
    expect(page.get_by_role("button", name="See the whole row")).to_have_count(0)
    shot(page, "help-outside")
    start(page, "detail")
    ready(page)
    page.get_by_label("Type it here.").fill("Serial 77")
    shot(page, "help-detail")
    page.get_by_role("button", name="Submit").first.click()
    expect(page.locator(".sign")).to_contain_text("Level 1: Bronze!")
    assert fake()["answers"][-1]["as_written"] == "Serial 77"


@flow
def help_with_the_keyboard_open(_: BrowserContext, page: Page) -> None:
    """The number, its box and Submit are on the screen together. On a whole form the photo stays."""
    if not page.evaluate("matchMedia('(pointer: coarse)').matches"):
        return  # a computer with a mouse has no keyboard on its screen
    for mode, box in (("normal", "#answer"), ("outside", "#answer"), ("detail", "#answer"), ("whole", "#f-valid")):
        page.set_viewport_size({"width": 360, "height": 640})
        start(page, mode)
        page.locator(box).click()
        page.set_viewport_size({"width": 360, "height": 300})
        page.wait_for_timeout(300)
        parts = [".close-up", box] + ([] if mode == "whole" else ["#work form .main", "#work form .main + button"])
        for part in parts:
            expect(page.locator(part).first).to_be_in_viewport(ratio=.98)
        if mode == "normal":
            ready(page)
            page.keyboard.type("147")
            page.locator("#work form button").first.click()  # must not move under the finger
            expect(page.locator(".sign")).to_contain_text("Level 1: Bronze!")
            assert fake()["answers"][-1]["as_written"] == "147"
            ready(page)  # the next number, with the keyboard still open
            expect(page.locator("#answer")).to_be_focused()
            for part in parts:
                expect(page.locator(part).first).to_be_in_viewport(ratio=.98)
            shot(page, "help-keyboard")


@flow
def help_forget(_: BrowserContext, page: Page) -> None:
    start(page)
    expect(page.locator(".close-up")).to_be_visible()
    page.goto(BASE + "/help")
    page.get_by_text("What we keep").click()
    warnings: list[str] = []

    def accept(d: Dialog) -> None:
        warnings.append(d.message)
        d.accept()

    page.once("dialog", accept)
    page.get_by_role("button", name="Forget this phone").click()
    expect(page.get_by_text("OurTally has forgotten this phone.")).to_be_visible()
    assert "will no longer count." in warnings[0]
    shot(page, "help-forgotten")
    page.get_by_role("button", name="Start").click()
    expect(page.locator(".close-up")).to_be_visible()
