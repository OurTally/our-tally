"""One form: its numbers, its photo, and reporting a mistake."""
import json
from typing import Any

from browser import BASE, fake, flow, ready, shot
from playwright.sync_api import BrowserContext, Page, Route, expect


@flow
def form_shows_who_checked(_: BrowserContext, page: Page) -> None:
    """Never how many people confirmed a number, though the API gives it. A form people are reading shows no vote at all."""
    page.goto(BASE + "/form/frm_b")  # a ward form that was read: its numbers are on the page that compares them
    expect(page.get_by_text("compared it with our tally")).to_be_visible()
    expect(page.locator(".numbers li, .status")).to_have_count(0)
    form = page.request.get(BASE + "/forms/frm_3").json()
    form["votes"][0]["people"] = 4
    form["votes"][3] |= {"settled_by": "reviewer", "people": None}
    form["votes"][2] |= {"settled_by": "iebc", "people": None}
    form["flags"] = ["cut_off", "filled_from_b"]
    page.route("**/forms/frm_3", lambda route: route.fulfill(json=form))
    page.goto(BASE + "/form/frm_3")
    rows = page.locator(".numbers li")
    expect(rows.nth(3).locator(".by")).to_have_text("decided by a reviewer")
    expect(rows.nth(2).locator(".by")).to_have_text("from IEBC's constituency form")
    expect(page.locator(".numbers .by")).to_have_count(2)
    expect(page.get_by_text("Read by AI")).to_have_count(0)
    expect(page.locator(".totals li").filter(has_text="Valid votes").locator(".by")).to_have_count(0)  # a total
    shot(page, "form-people", True)
    assert page.locator(".totals .order").count() == 0 and page.locator(".totals").get_by_text("Valid votes", exact=True).count() == 1
    form["counts"]["valid"] |= {"value": 1, "as_written": "1"}
    page.reload()
    expect(page.locator(".totals").get_by_text("The form gives this total twice")).to_be_visible()
    shot(page, "form-differ", True)
    page.goto(BASE + "/form/frm_2")
    expect(page.get_by_text("AI was not sure about every number.")).to_be_visible()
    expect(page.locator(".numbers .place")).to_have_count(13)
    expect(page.locator(".numbers li").filter(has=page.locator(".number"))).to_contain_text(["Registered voters"])  # from IEBC's list


@flow
def report_a_number(_: BrowserContext, page: Page) -> None:
    page.goto(BASE + "/form/frm_4")
    page.get_by_role("button", name="Report a mistake").click()
    page.get_by_label("Wrong number").check()
    page.get_by_role("button", name="Submit").click()
    expect(page.locator("dialog .message")).to_have_text("Which number?")
    page.get_by_label("Which number?").select_option(label="Barasa Peter")
    page.get_by_label("Tell us more").fill("I see 225")
    shot(page, "report-number")
    page.get_by_role("button", name="Submit").click()
    expect(page.get_by_text("Your report does not change the tally.")).to_be_visible()
    assert fake()["reports"][-1] == {"version_id": "ver_4", "problem": "wrong_number", "field": "candidate_2", "note": "I see 225"}


@flow
def report_a_whole_form(_: BrowserContext, page: Page) -> None:
    for path in ("/form/frm_4", "/compare/frm_b"):
        page.goto(BASE + path)
        page.get_by_role("button", name="Report a mistake").click()
        page.get_by_role("button", name="Submit").click()
        expect(page.get_by_text("Choose what is wrong.")).to_be_visible()
        page.get_by_label("Wrong polling station").check()
        shot(page, "report-form")
        page.get_by_role("button", name="Submit").click()
        expect(page.get_by_text("Thank you. People will read the form again.")).to_be_visible()
        shot(page, "report-thanks")
        assert fake()["reports"][-1]["problem"] == "wrong_station"


@flow
def review_a_station(_: BrowserContext, page: Page) -> None:
    """A station with a form for every seat: the reviewer is asked which form it is only when the API needs it."""
    sent: list[Any] = []
    case = {"id": "tsk_s", "kind": "station", "reason": "report", "fields": [{"field": "station", "label": "Station code"}],
            "answers": [], "ai_recheck": None, "flags": [], "notes": [], "close_up_url": None, "whole_form_url": "/web/icon.svg",
            "other_form_url": "/web/icon.svg", "decided": False}

    def decide(route: Route) -> None:
        sent.append(route.request.post_data_json)
        if len(sent) == 1:
            problem = {"code": "form_type_needed", "detail": "Say which type this is."}
            route.fulfill(status=422, content_type="application/problem+json", body=json.dumps(problem))
        else:
            route.fulfill(json={"settled": True})

    page.route("**/reviews/next", lambda r: r.fulfill(json=None, status=204) if sent else r.fulfill(json={"id": "tsk_s"}))
    page.route("**/reviews/tsk_s", lambda r: r.fulfill(json=case))
    page.route("**/reviews/tsk_s/decision", decide)
    page.goto(BASE + "/review")
    expect(page.get_by_role("button", name="See the other form")).to_be_visible()
    expect(page.get_by_label("Which form is this?")).to_be_hidden()
    page.locator(".entry input").fill("901901900100102")
    page.get_by_label("Why (everyone will see this)").fill("The code is printed at the top.")
    page.get_by_role("button", name="Save decision").click()
    page.get_by_label("Which form is this?").select_option("35A")
    shot(page, "review-station")
    page.get_by_role("button", name="Save decision").click()
    expect(page.get_by_text("Your decision is public.")).to_be_visible()
    assert "form_type" not in sent[0] and sent[1]["form_type"] == "35A", sent


@flow
def review_a_whole_form(_: BrowserContext, page: Page) -> None:
    """On a phone the photo fits, an empty box says so beside it, and a sign-in that ended loses nothing typed."""
    sent: list[Any] = []
    fields = [{"field": f"candidate_{n}", "label": f"Candidate {n}"} for n in range(1, 9)]
    case = {"id": "tsk_w", "kind": "whole_form", "reason": "doubt", "fields": fields, "answers": [], "ai_recheck": None, "flags": [],
            "notes": [], "close_up_url": None, "whole_form_url": "/fake-photo/2", "other_form_url": None, "decided": False}

    def decide(route: Route) -> None:
        sent.append(route.request.post_data_json)
        route.fulfill(status=401, json={"code": "sign_in_needed"}) if len(sent) == 1 else route.fulfill(json={"settled": True})

    page.route("**/reviews/next", lambda r: r.fulfill(json=None, status=204) if len(sent) > 1 else r.fulfill(json={"id": "tsk_w"}))
    page.route("**/reviews/tsk_w", lambda r: r.fulfill(json=case))
    page.route("**/reviews/tsk_w/decision", decide)
    page.route("**/staff/session**", lambda r: r.fulfill(json={}))
    page.goto(BASE + "/review")
    expect(page.locator(".sheet-photo img")).to_be_visible()
    shot(page, "review-whole")
    expect(page.get_by_label("Why (everyone will see this)")).to_be_hidden()  # needed only to move a form or leave it out
    page.get_by_role("button", name="Save decision").click()
    expect(page.locator(".entry").first.get_by_text("type the number")).to_be_in_viewport()
    for box in page.locator(".entry input").all():
        box.fill("12")
    page.get_by_role("button", name="Save decision").click()
    page.evaluate("""() => { PublicKeyCredential.parseRequestOptionsFromJSON = (x) => x;
        navigator.credentials.get = async () => ({ toJSON: () => ({}) }); }""")
    page.get_by_role("button", name="Sign in with your passkey").click()
    expect(page.get_by_text("Your decision is public.")).to_be_visible()
    assert sent[0] == sent[1] and len(sent[1]["fields"]) == 8, sent


@flow
def every_number_once(_: BrowserContext, page: Page) -> None:
    """No label twice on a form page. The voters of the official list are there only when the form has no such number."""
    for name in ("frm_1", "frm_2", "frm_3", "frm_4"):
        page.goto(f"{BASE}/form/{name}")
        expect(page.locator(".numbers li").first).to_be_visible()
        labels = page.locator(".numbers .who").evaluate_all("all => all.map((e) => e.firstChild.textContent)")
        lines = [line.strip().lower() for line in page.locator("#form").inner_text().splitlines()]
        assert [x for x in labels if lines.count(x.lower()) > 1 or labels.count(x) > 1] == [], (name, labels)
        expect(page.locator(".photo-side").get_by_text("registered voters")).to_have_count(0)
    form = page.request.get(BASE + "/forms/frm_3").json()
    del form["counts"]["registered"]
    form["station"]["registered_voters"] = 698
    page.route("**/forms/frm_3", lambda route: route.fulfill(json=form))
    page.goto(BASE + "/form/frm_3")
    expect(page.get_by_text("698 registered voters")).to_have_count(1)


@flow
def back_closes_the_photo(_: BrowserContext, page: Page) -> None:
    """Phone Back closes the photo and stays on the page: a number typed before is still there."""
    page.goto(BASE + "/form/frm_3")
    page.goto(BASE + "/help")
    ready(page)
    page.locator("#answer").fill("147")
    for close in (page.go_back, page.get_by_role("button", name="Close", exact=True).click):
        page.locator(".close-up").first.click()
        expect(page.locator("dialog.photo")).to_be_visible()
        close()
        expect(page.locator("dialog.photo")).to_have_count(0)
        expect(page.locator("#answer")).to_have_value("147")
    page.wait_for_timeout(300)  # closing takes its own step back first
    page.go_back()
    expect(page.locator(".sheet-photo")).to_be_visible()


@flow
def bigger_keeps_the_votes(_: BrowserContext, page: Page) -> None:
    """Making the photo bigger, and turning the phone, keeps the column of votes on the screen."""
    page.set_viewport_size({"width": 360, "height": 640})
    page.goto(BASE + "/form/frm_3")
    page.locator(".sheet-photo").click()
    seen = """() => { const f = document.querySelector('.photo-frame'), w = f.firstChild.offsetWidth;
        return f.scrollLeft < w * .78 && f.scrollLeft + f.clientWidth > w * .88; }"""
    expect(page.locator(".photo-frame img")).to_have_js_property("naturalWidth", 1240)  # the photo is there
    for _ in range(3):
        page.get_by_role("button", name="Bigger").click()
        assert page.evaluate(seen), "the votes are off the screen"
    page.set_viewport_size({"width": 640, "height": 360})
    page.wait_for_timeout(200)
    assert page.evaluate(seen), "the votes are off the screen after turning"


@flow
def compare_shows_a_pdf_form(_: BrowserContext, page: Page) -> None:
    """Most real forms are PDFs, which a browser cannot show as a picture, so the photo is our normalized copy."""
    form = page.request.get(BASE + "/forms/frm_b").json()
    form["image"] |= {"url": "/files/originals/form.pdf", "media_type": "application/pdf"}
    page.route("**/forms/frm_b", lambda route: route.fulfill(json=form))
    page.route("**/form.pdf", lambda route: route.fulfill(body=b"%PDF-1.4\n%%EOF", content_type="application/pdf"))
    page.goto(BASE + "/compare/frm_b")
    page.get_by_role("button", name="See the photo of form 36B").click()
    expect(page.locator(".photo-frame img")).to_have_js_property("naturalWidth", 1240)
    shot(page, "compare-photo")
    page.get_by_role("button", name="Close", exact=True).click()
    expect(page.get_by_role("link", name="See the original.")).to_have_attribute("href", "/files/originals/form.pdf")
