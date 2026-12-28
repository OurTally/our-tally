"""The thanks after an answer, the levels, and asking a friend."""
from urllib.parse import unquote

from browser import BASE, fake, flow, ready, send, shot, start
from playwright.sync_api import BrowserContext, Page, expect


def had_sent(page: Page, n: int, today: int | None = None) -> None:
    page.evaluate("([n, today]) => { localStorage.setItem('sent', n); localStorage.setItem('today', JSON.stringify({day: new Date().toDateString(), n: today})); }",
                  [n, n if today is None else today])


@flow
def reward_is_the_same(_: BrowserContext, page: Page) -> None:
    """Every answer gets the same thanks, whatever was answered. Skipping gets none."""
    start(page)
    seen = []
    for name in ("", "No number", "Number not clear"):
        ready(page)
        had_sent(page, 6)
        if name:
            if name != "No number":  # in sight, not under "I can't read it"
                page.locator("#work summary", has_text="I can't read it").click()
            page.get_by_role("button", name=name).click()
        else:
            page.locator("#answer").fill("12")
            page.keyboard.press("Enter")
        expect(page.locator(".sign")).to_have_text("Thank you! +10 70 points")
        expect(page.locator("#said")).to_have_text("Saved. Next number.")
        expect(page.locator("canvas")).to_have_count(1)
        seen.append([page.locator(x).inner_text().split("\nThank you")[0] for x in (".standing", ".share", "#levels")])
    assert seen[0] == seen[1] == seen[2], seen
    ready(page)
    expect(page.locator(".sign")).to_have_count(0, timeout=4000)
    page.locator("#work summary", has_text="I can't read it").click()
    page.get_by_role("button", name="Skip").click()
    ready(page)
    expect(page.locator(".sign")).to_have_count(0)


@flow
def levels(_: BrowserContext, page: Page) -> None:
    start(page)
    for before, title, line in ((0, "Level 1: Bronze!", "30 more points to Level 2."), (3, "Level 2!", "40 more points to Level 3."),
                                (78, "Level 10: Silver!", "160 more points to Level 11."), (1690, "Level 50: Legend!", "You reached the highest level."),
                                (2000, "Thank you!", "You reached the highest level.")):
        had_sent(page, before)
        send(page, "7", title)
        shot(page, f"reward-{before + 1}")
        page.get_by_text("See all levels").click()
        expect(page.get_by_text(line)).to_be_visible()
        page.get_by_text("See all levels").click()
        expect(page.locator(".share")).to_have_count(1)
        level = title.removeprefix("Level ").split(":")[0].rstrip("!")
        expect(page.get_by_text("Ask a friend to help" if before == 2000 else f"You reached Level {level}. Share it")).to_be_visible()


@flow
def confetti_ends_and_never_piles_up(_: BrowserContext, page: Page) -> None:
    start(page)
    ready(page)
    had_sent(page, 78)
    send(page, "8", "Level 10: Silver!")
    page.wait_for_timeout(4500)
    expect(page.locator("canvas")).to_have_count(1)  # a big step lasts about 7 seconds
    send(page, "8", "Thank you!")
    expect(page.locator("canvas")).to_have_count(1)
    assert page.locator("canvas").evaluate("e => getComputedStyle(e).pointerEvents") == "none"
    expect(page.locator("canvas")).to_have_count(0, timeout=6000)
    page.emulate_media(reduced_motion="reduce")
    send(page, "9", "Thank you!")
    expect(page.locator("canvas")).to_have_count(0)
    assert page.locator(".new").evaluate("e => getComputedStyle(e).animationName") == "none"


@flow
def sharing(_: BrowserContext, page: Page) -> None:
    """Only links: nothing is loaded from WhatsApp, and the page and its number stay. The message says what the person did."""
    asked: list[str] = []
    page.context.on("request", lambda r: asked.append(r.url))
    start(page)
    ready(page)
    expect(page.locator(".share")).to_have_count(0)  # not before the first answer
    votes, seconds = "Kenya's 2027 general election \U0001F1F0\U0001F1EA", "One number takes a few seconds"
    for before, today, title, words, short, path in (
            (0, 0, "Level 1", f"I just helped tally {votes} {seconds}. Try it:", "I just helped tally Kenya's 2027 general election.", "/help?shared"),
            (52, 39, "Thank you!", f"I just read 40 numbers to help tally {votes} I'm on Level 8. Can you beat me? {seconds}:",
             "I just read 40 numbers to help tally Kenya's 2027 general election.", "/help?level=8&read=40"),
            (78, 78, "Silver", f"I just reached Silver, Level 10, helping tally {votes} Can you beat me? {seconds}:",
             "I just reached Silver, Level 10, helping tally Kenya's 2027 general election.", "/help?level=10&read=79")):
        had_sent(page, before, today)
        send(page, "7", title)
        whatsapp = page.get_by_role("link", name="WhatsApp")
        message = unquote((whatsapp.get_attribute("href") or "").removeprefix("https://wa.me/?text="))
        assert message == f"{words} {BASE}{path}", message
        assert whatsapp.get_attribute("rel") == "noopener noreferrer" and whatsapp.get_attribute("target") == "_blank"
        phone = page.evaluate("matchMedia('(pointer: coarse)').matches")
        sms = page.get_by_role("link", name="SMS")
        expect(sms).to_have_count(int(phone))  # a computer has no SMS
        if phone:
            message = unquote((sms.get_attribute("href") or "").removeprefix("sms:?&body="))
            assert message.startswith(short) and message.endswith(f" {BASE}{path}"), message
            assert message.isascii() and len(message) <= 160, message
    assert all(url.startswith((BASE, "data:", "blob:")) for url in asked), asked


@flow
def from_a_friend(_: BrowserContext, page: Page) -> None:
    """A friend's link opens on a number. Its level is a whole number from 1 to 50, or nothing."""
    fake("/normal", "POST")
    for level, shown in (("7", True), ("50", True), ("51", False), ("0", False), ("07", False), ("1e1", False), ("<b>7", False)):
        page.goto(f"{BASE}/help?level={level}")
        ready(page)
        expect(page.get_by_text(f"Help tally Kenya's 2027 general election. Can you beat your friend's Level {level}?")).to_have_count(int(shown))
        expect(page.locator(".friend")).to_have_count(int(shown))
    for read, shown in (("40", True), ("100000", True), ("100001", False), ("-4", False), ("4 votes", False), ("1", False)):
        page.goto(f"{BASE}/help?level=7&read={read}")
        ready(page)
        expect(page.get_by_text(f"Your friend read {'100,000' if read == '100000' else read} numbers and is on Level 7. Can you beat that?")).to_have_count(int(shown))
        expect(page.locator(".friend")).to_have_count(1)
    page.goto(BASE + "/help?level=7&read=40")
    ready(page)
    shot(page, "from-a-friend")
    send(page, "12")
    expect(page.locator(".friend")).to_have_count(0)
