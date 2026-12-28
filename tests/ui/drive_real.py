"""Try the pages against the real API with the data from tests/ui/seed.py, with a pretend passkey device. Run it once per seed.
python tests/ui/drive_real.py OUT_FOLDER ADMIN_LINK REVIEWER_LINK      (the links seed.py prints)"""
import re
import sys
from collections.abc import Callable

from browser import OUT, fits, give_reason, no_codes, problems, ready, settled, watch
from playwright.sync_api import Browser, Page, Route, expect, sync_playwright
from real_decided import correct_a_decision

ADMIN, REVIEWER = sys.argv[2], sys.argv[3]
BASE = ADMIN.split("/admin")[0]
STAFF: dict[str, Page] = {}  # an invitation link works once


def look(page: Page, name: str) -> None:
    """A full screenshot at each size, light and dark."""
    for width in (360, 768, 1280):
        for scheme in ("light", "dark"):
            page.set_viewport_size({"width": width, "height": 800})
            page.emulate_media(color_scheme=scheme)
            fits(page, f"{name}-{width}-{scheme}")
            page.screenshot(path=OUT / f"real-{name}-{width}-{scheme}.png", full_page=True)
    page.emulate_media(color_scheme="light")


def signed_in(browser: Browser, link: str, name: str) -> Page:
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    watch(page, name, (401, 403))
    device = context.new_cdp_session(page)
    device.send("WebAuthn.enable")
    device.send("WebAuthn.addVirtualAuthenticator", {"options": {
        "protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True, "isUserVerified": True}})
    page.goto(link)
    look(page, f"{name}-invite")
    page.get_by_role("button", name="Create a passkey").click()
    return page


def public(browser: Browser) -> None:
    page = browser.new_context().new_page()
    watch(page, "real public", (404,))  # the made-up photos have no small copy, so the page takes the original
    page.goto(BASE)
    settled(page)
    expect(page.get_by_role("heading", name="of 12 forms tallied")).to_be_visible()
    look(page, "home")
    page.set_viewport_size({"width": 360, "height": 740})
    page.get_by_role("link", name="Mfano").first.click()
    page.get_by_role("link", name="Mfano North").click()
    page.get_by_role("link", name="Kijiji").click()
    expect(page.locator(".trail b")).to_have_text("Kijiji")
    look(page, "ward")
    page.goto(BASE + "/find?q=secondary")
    page.locator("#found summary").click()
    look(page, "search")
    page.locator("#found .streams a").first.click()
    expect(page.get_by_role("heading", name="Example Secondary School")).to_be_visible()
    page.get_by_text("What changed", exact=True).click()
    expect(page.locator(".story li").first).to_be_visible()
    look(page, "form")
    page.get_by_role("button", name="Report a mistake").click()
    page.get_by_label("I can't read the photo").check()
    page.get_by_role("button", name="Submit").click()
    expect(page.get_by_text("Thank you. People will read the form again.")).to_be_visible()
    page.reload()  # what was open stays open
    expect(page.get_by_role("heading", name="Reported mistakes")).to_be_visible()
    expect(page.get_by_text("1 person reported a possible mistake: I can't read the photo")).to_be_visible()
    page.goto(BASE + "/find?q=90190190010010")  # the first digits of a code are understood, but never shown
    page.locator("#found summary").click()
    no_codes(page, "real search")
    page.get_by_role("link", name="Stream 2 of 3").click()
    expect(page.get_by_text("This form cannot be used.")).to_be_visible()
    expect(page.get_by_text("Reason: The photo shows a form for a different ward.")).to_be_visible()


def fill_in(page: Page) -> None:
    ready(page)  # a new number takes no taps for half a second
    if page.locator(".entry").count():
        for box in page.locator(".entry input").all():
            box.fill("1")
    else:
        page.locator("#answer").fill("012")


def helping(browser: Browser) -> None:
    page = browser.new_context(viewport={"width": 360, "height": 640}).new_page()
    watch(page, "real help")
    page.goto(BASE + "/help")
    expect(page.locator(".close-up")).to_be_visible()
    fill_in(page)
    page.screenshot(path=OUT / "real-help.png")
    page.get_by_role("button", name="Submit").first.click()
    expect(page.locator(".sign")).to_contain_text("Level 1: Bronze!")
    page.screenshot(path=OUT / "real-help-thanks.png")
    expect(page.locator("#work")).not_to_have_attribute("data-still", re.compile(".*"))
    page.locator("#work details summary").first.click()
    page.locator("#work summary", has_text="Report a mistake").click()
    page.get_by_label("Wrong form").check()
    page.get_by_role("button", name="Submit", exact=True).last.click()
    expect(page.locator(".sign", has_text="Thank you. Here is another number.").or_(page.get_by_role("heading", name="All done. Thank you!"))).to_be_visible()
    page.goto(BASE + "/help")
    page.get_by_text("What we keep").click()
    page.once("dialog", lambda d: d.accept())
    page.get_by_role("button", name="Forget this phone").click()
    expect(page.get_by_text("OurTally has forgotten this phone.")).to_be_visible()


def an_hour_later(route: Route) -> None:
    """The server counts at each full hour, and the page leaves out names with no numbers yet. Pretend that hour has passed."""
    board = (reply := route.fetch()).json()
    route.fulfill(response=reply, json={**board, "top": [{**x, "count": max(x["count"], 1)} for x in board["top"]]})


def names(browser: Browser) -> None:
    """A volunteer chooses a name, somebody reports it, a reviewer strikes it off with their progress."""
    phone, other = (browser.new_context(viewport={"width": 360, "height": 640}).new_page() for _ in range(2))
    watch(phone, "real leaderboard")
    phone.goto(BASE + "/help")
    expect(phone.locator(".close-up")).to_be_visible()
    fill_in(phone)
    phone.get_by_role("button", name="Submit").first.click()
    expect(phone.locator(".sign")).to_contain_text("Level 1: Bronze!")
    phone.goto(BASE + "/leaderboard")
    phone.get_by_label("Your name on the leaderboard").fill("Kiti Moto")
    phone.get_by_role("button", name="Show my name").click()
    expect(phone.locator(".mine")).to_contain_text("Kiti Moto (you)")
    look(phone, "leaderboard")
    other.route("**/leaders", an_hour_later)
    other.goto(BASE + "/leaderboard")
    other.locator(".leaders summary", has_text="Kiti Moto").click()
    other.get_by_role("button", name="Report this name").click()
    expect(other.get_by_text("Thank you. A reviewer will look at this name.")).to_be_visible()
    page = STAFF["reviewer"] = signed_in(browser, REVIEWER, "reviewer")
    expect(page.get_by_role("heading", name="Someone reported a possible mistake")).to_be_visible()
    page.goto(BASE + "/names")
    expect(page.locator(".switch", has_text="Kiti Moto")).to_contain_text("1 report")
    look(page, "names")
    page.locator(".switch", has_text="Kiti Moto").get_by_role("button", name="Strike off").click()
    page.get_by_label("Why").select_option(label="Campaigning")
    page.get_by_label("Also reset their progress.").check()
    page.screenshot(path=OUT / "real-names-strike.png")
    page.get_by_role("dialog").get_by_role("button", name="Strike off").click()
    expect(page.get_by_text('"Kiti Moto" is off the leaderboard.')).to_be_visible()
    phone.goto(BASE + "/help")
    expect(phone.get_by_text("Your points start again from zero.")).to_be_visible()
    expect(phone.locator(".standing")).to_have_count(0)
    other.reload()
    settled(other)
    expect(other.get_by_text("Kiti Moto")).to_have_count(0)


def reviewer(browser: Browser) -> None:
    page = STAFF["reviewer"]
    page.goto(BASE + "/review")
    expect(page.get_by_role("heading", name="Someone reported a possible mistake")).to_be_visible()
    settled(page)
    page.get_by_text("Notes from the public").click()
    expect(page.get_by_text("<b>I see 225</b>")).to_be_visible()  # shown as text, not as HTML
    look(page, "review-case")
    page.get_by_role("button", name="Save decision").click()
    page.locator(".entry input").fill("148")
    expect(page.get_by_label("Why (everyone will see this)")).to_be_hidden()  # a number needs no reason
    page.get_by_role("button", name="Save decision").click()
    expect(page.get_by_text("Your decision is public.")).to_be_visible()
    page.get_by_label("This form cannot be used").check()
    page.get_by_label("Why (everyone will see this)").fill("The photo is from another ward.")
    look(page, "review-not-usable")
    page.get_by_role("button", name="Save decision").click()
    expect(page.get_by_text("No cases waiting.")).to_be_visible()
    correct_a_decision(page, look)
    page.get_by_text("Where I’m signed in").click()
    expect(page.get_by_text("(this device)")).to_be_visible()
    look(page, "review-empty")
    page.get_by_role("button", name="Sign out", exact=True).click()
    page.get_by_role("button", name="Sign in with your passkey").click()  # the same passkey, the ordinary way
    expect(page.get_by_text("No cases waiting.")).to_be_visible()
    page.goto(BASE + "/admin")
    expect(page.get_by_text("Only an admin can do this.")).to_be_visible()


def admin(browser: Browser) -> None:
    page = signed_in(browser, ADMIN, "admin")
    expect(page.get_by_role("heading", name="Pending work")).to_be_visible()
    look(page, "admin")
    page.get_by_role("link", name="People", exact=True).click()
    settled(page)
    expect(page.get_by_text("Test numbers: 7 wrong, 1 right.").first).to_be_visible()
    look(page, "admin-people")
    page.get_by_role("button", name="Suspend").first.click()
    page.screenshot(path=OUT / "real-admin-suspend.png")
    give_reason(page, "Suspend")
    expect(page.get_by_text("Volunteer suspended.").first).to_be_visible()
    page.get_by_role("link", name="Settings", exact=True).click()
    expect(page.get_by_label("Answers needed in most cases", exact=True)).to_be_visible()
    look(page, "admin-settings")
    page.get_by_label("Answers needed in most cases", exact=True).fill("4")
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Answers needed in most cases: 3 to 4")).to_be_visible()
    give_reason(page, "Save")
    expect(page.get_by_text("Saved.")).to_be_visible()
    expect(page.get_by_label("Answers needed in most cases", exact=True)).to_have_value("4")
    page.locator(".switch", has_text="Invite volunteers to tally").get_by_role("button").click()
    give_reason(page, "Switch on")
    expect(page.get_by_text("Invite volunteers to tally: on").first).to_be_visible()
    page.get_by_role("link", name="Elections", exact=True).click()
    expect(page.get_by_role("link", name="Look")).to_be_visible()
    look(page, "admin-elections")
    page.get_by_role("link", name="Look").click()
    expect(page.get_by_text("Late Name Added")).to_be_visible()
    look(page, "admin-change")
    page.get_by_role("button", name="Approve").click()
    give_reason(page, "Approve")
    expect(page.get_by_text("Change approved.").first).to_be_visible()
    page.get_by_role("link", name="All elections").click()
    page.get_by_role("link", name="Set up").click()
    expect(page.get_by_text("You can open the election when the first and last steps are done and one seat is checked.")).to_be_visible()
    expect(page.get_by_role("button", name="Open election")).to_have_count(0)
    page.get_by_role("link", name="All elections").click()
    page.get_by_role("link", name="People", exact=True).click()
    page.get_by_label("Show").select_option("staff")
    expect(page.get_by_text("reviewer-one").first).to_be_visible()
    page.locator(".block", has_text="reviewer-one").get_by_role("button", name="Sign out").first.click()
    give_reason(page, "Sign out")
    expect(page.get_by_text("The session was ended.")).to_be_visible()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    checks: list[Callable[[Browser], None]] = [public, helping, names, reviewer, admin]
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        for check in checks:
            try:
                check(browser)
                print("  ok  ", check.__name__)
            except Exception as error:  # noqa: BLE001 - one broken page must not hide the others
                problems.append(f"{check.__name__}: {str(error)[:500]}")
                print("  FAIL", check.__name__)
        browser.close()
    print("\n".join(problems) or "No problems found.")
    sys.exit(bool(problems))


if __name__ == "__main__":
    main()
