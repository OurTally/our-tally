"""Starting to help with a bot check, and asking for messages. Nothing here reaches Cloudflare or a push service."""
from browser import BASE, fake, flow, send, shot, start
from playwright.sync_api import BrowserContext, Page, Route, expect

CLOUDFLARE = "https://challenges.cloudflare.com/**"
# Stands in for Cloudflare's script. It shows a frame from the same address, so the page's policy is tried too.
FAKE_CHECK = """window.turnstile = {render(box, options) {
  const frame = document.createElement("iframe");
  frame.src = "https://challenges.cloudflare.com/frame";
  frame.onload = () => { PASSES ? options.callback("a-good-token") : options["error-callback"]("300"); };
  box.append(frame);
}};"""


def cloudflare(page: Page, passes: bool) -> None:
    def reply(route: Route) -> None:
        if route.request.url.endswith("/frame"):
            route.fulfill(content_type="text/html", body="<p>A pretend check</p>")
        else:
            route.fulfill(content_type="text/javascript", body=FAKE_CHECK.replace("PASSES", str(passes).lower()))
    page.unroute(CLOUDFLARE)
    page.route(CLOUDFLARE, reply)


@flow
def help_bot_check(_: BrowserContext, page: Page) -> None:
    page.route(CLOUDFLARE, lambda route: route.abort())
    start(page, "bot_check")
    expect(page.get_by_text("The check did not load.")).to_be_visible()
    shot(page, "bot-not-loaded")
    cloudflare(page, passes=False)
    page.get_by_role("button", name="Try again").click()
    expect(page.get_by_text("We could not confirm you are a person.")).to_be_visible()
    shot(page, "bot-failed")
    cloudflare(page, passes=True)
    page.reload()
    page.get_by_role("button", name="Start").click()
    expect(page.locator(".close-up")).to_be_visible()
    policies = {path: page.request.get(BASE + path).headers["content-security-policy"] for path in ("/help", "/", "/review", "/web/js/bot.js")}
    assert "script-src 'self' https://challenges.cloudflare.com;" in policies["/help"], policies
    assert not any("cloudflare" in policies[path] for path in ("/", "/review", "/web/js/bot.js")), policies
    fake("/normal", "POST")
    assert "cloudflare" not in page.request.get(BASE + "/help").headers["content-security-policy"]


# A test browser has no push service, so the address is made up. The rest, the worker too, is the browser's own.
FAKE_PUSH = """PushManager.prototype.subscribe = function (options) {
  window.asked = {key: options.applicationServerKey.length, visible: options.userVisibleOnly};
  return Promise.resolve({toJSON: () => ({endpoint: "https://fcm.googleapis.com/made-up", expirationTime: null, keys: {p256dh: "p", auth: "a"}})});
};"""


def answer_three(page: Page) -> None:
    for n in range(1, 4):
        expect(page.locator(".close-up")).to_be_visible()
        expect(page.get_by_role("button", name="Tell me when to help")).to_have_count(0)
        send(page, "12", "Level 1: Bronze!" if n == 1 else "Thank you!")


@flow
def help_messages(context: BrowserContext, page: Page) -> None:
    context.grant_permissions(["notifications"])
    page.add_init_script(FAKE_PUSH)
    start(page)
    answer_three(page)
    expect(page.get_by_role("button", name="Tell me when to help")).to_be_visible()
    shot(page, "messages-offer")
    page.get_by_role("button", name="Tell me when to help").click()
    page.get_by_label("Daily message limit").select_option("3")
    page.get_by_text("Quiet hours").click()
    page.get_by_label("From").fill("12:00")
    page.get_by_role("button", name="Turn on messages").click()
    expect(page.get_by_text("Choose both times or leave both blank.")).to_be_visible()
    page.get_by_label("To", exact=True).fill("14:00")
    shot(page, "messages")
    page.get_by_role("button", name="Turn on messages").click()
    expect(page.get_by_role("button", name="Messages are on. Change")).to_be_visible()
    assert page.evaluate("window.asked") == {"key": 65, "visible": True}
    assert fake()["messages"] == {"per_day": 3, "quiet_from": "12:00", "quiet_to": "14:00", "nights": False, "subscription": {
        "endpoint": "https://fcm.googleapis.com/made-up", "keys": {"p256dh": "p", "auth": "a"}}}
    page.goto(BASE + "/help")
    shot(page, "messages-on", True)
    page.get_by_role("button", name="Messages are on. Change").click()
    page.get_by_text("Quiet hours").click()
    expect(page.get_by_label("From")).to_have_value("12:00")
    page.get_by_label("Send messages between 22:00").check()
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert fake()["messages"]["nights"] is True
    page.get_by_role("button", name="Messages are on. Change").click()
    page.get_by_role("button", name="Turn off messages").click()
    expect(page.get_by_text("Messages are off.")).to_be_visible()
    assert fake()["messages"] is None


@flow
def help_messages_refused(context: BrowserContext, page: Page) -> None:
    page.add_init_script("Notification.requestPermission = () => Promise.resolve('denied');")
    start(page)
    answer_three(page)
    page.get_by_role("button", name="Tell me when to help").click()
    page.get_by_role("button", name="Turn on messages").click()
    expect(page.get_by_text("Your browser has blocked messages")).to_be_visible()
    shot(page, "messages-blocked")
    page.reload()
    expect(page.locator(".close-up")).to_be_visible()
    expect(page.get_by_role("button", name="Tell me when to help")).to_have_count(0)  # never on arrival
    assert fake()["messages"] is None


@flow
def help_messages_on_an_iphone(context: BrowserContext, page: Page) -> None:
    page.add_init_script("""Object.defineProperty(navigator, "userAgent", {get: () => "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"});
        delete window.PushManager; delete window.Notification;""")
    start(page)
    answer_three(page)
    page.get_by_role("button", name="Tell me when to help").click()
    expect(page.get_by_text("On an iPhone or iPad")).to_be_visible()
    shot(page, "messages-iphone")


@flow
def help_messages_not_set_up(context: BrowserContext, page: Page) -> None:
    start(page, "no_messages")
    answer_three(page)
    page.wait_for_load_state("networkidle")
    expect(page.get_by_role("button", name="Tell me when to help")).to_have_count(0)
