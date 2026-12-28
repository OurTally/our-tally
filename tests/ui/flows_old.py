"""Old phones: the same pages after taking away what Chrome 80 to 102 and Safari 14 do not have. ops/check_old_browsers.py
looks for words such browsers cannot even read; this looks at what js/old.js fills in."""

from browser import BASE, flow, ready, settled, shot
from playwright.sync_api import BrowserContext, Page, expect

GONE = """
for (const [on, names] of [[Array.prototype, ["at", "findLastIndex"]], [String.prototype, ["at", "replaceAll"]], [Object, ["hasOwn"]],
  [Element.prototype, ["replaceChildren", "getAnimations"]], [AbortSignal, ["timeout"]], [HTMLFormElement.prototype, ["requestSubmit"]],
  [HTMLDialogElement.prototype, ["showModal", "close"]]]) for (const name of names) delete on[name];
"""


@flow
def old_browser(context: BrowserContext, page: Page) -> None:
    context.add_init_script(GONE)
    page.goto(BASE)
    expect(page.locator(".headline")).to_contain_text("leads by")
    expect(page.locator("#candidates tbody tr").first).to_be_visible()
    page.goto(BASE + "/find?q=school")
    expect(page.locator("#found .rows > li").first).to_be_visible()
    page.goto(BASE + "/compare/frm_b")
    expect(page.locator(".compare > li").first).to_be_visible()
    page.goto(BASE + "/leaderboard")
    expect(page.locator(".leaders li").first).to_be_visible()
    page.goto(BASE + "/form/frm_1")
    settled(page)
    expect(page.locator("html.no-dialog")).to_have_count(1)
    page.locator(".sheet-photo").click()
    expect(page.locator("dialog.photo img")).to_be_visible()
    shot(page, "old-photo")
    page.get_by_role("button", name="Close").click()
    expect(page.locator("dialog")).to_have_count(0)
    page.get_by_role("button", name="Report a mistake").click()
    expect(page.locator("dialog h2")).to_be_in_viewport()
    shot(page, "old-report")
    page.keyboard.press("Escape")
    expect(page.locator("dialog")).to_have_count(0)
    page.goto(BASE + "/help")
    ready(page)
    page.locator("#answer").fill("45")
    page.get_by_role("button", name="Submit").first.click()
    expect(page.locator(".sign")).to_be_visible()


@flow
def too_old_says_so(context: BrowserContext, _: Page) -> None:
    """Never an empty page, and never "No network" when that is not the reason."""
    page = context.new_page()  # its errors are wanted
    page.route("**/js/text.js", lambda route: route.fulfill(content_type="text/javascript", body="let x = ;"))
    page.goto(BASE + "/form/frm_1")
    expect(page.get_by_text("This browser is too old for this page.")).to_be_visible()
    expect(page.get_by_text("did not load")).to_have_count(1)
    expect(page.get_by_text("did not load")).to_be_hidden()
    page.unroute("**/js/text.js")
    page.route("**/js/text.js", lambda route: route.abort())
    page.reload()
    expect(page.get_by_text("Part of this page did not load.")).to_be_visible()
    page.unroute("**/js/text.js")
    page.get_by_role("link", name="Try again").click()
    expect(page.locator(".numbers li").first).to_be_visible()
    page.close()
