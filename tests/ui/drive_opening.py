"""An admin takes an empty election to an open one, using only the pages. Real API, made-up data, a pretend passkey device.
TEST_DB=test_opening_ui uv run --with playwright python -m tests.ui.drive_opening OUT_FOLDER"""
import io
import os
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

NAME, PORT = os.environ["TEST_DB"], 58130
assert NAME.startswith("test_")
SERVER, SITE = os.environ.get("TEST_SERVER", "postgresql://ourtally:ourtally@127.0.0.1:55432"), f"http://localhost:{PORT}"
os.environ |= {"DATABASE_URL": f"{SERVER}/{NAME}", "S3_BUCKET": f"{NAME.replace('_', '-')}-forms", "OPENROUTER_API_KEY": "",
               "SITE_URL": SITE, "LOCAL": "true"}

import cv2
import numpy as np
import psycopg
import pypdfium2 as pdfium
from playwright.sync_api import Page, expect, sync_playwright
from psycopg.types.json import Jsonb

from app.db import audit, tx
from app.routes.setup import apply_change
from app.routes.staff import invite
from app.routes.uploads import ingest
from app.service_accounts import create
from app.setup import main as make_tables

OUT = Path(sys.argv[1])
ELECTION, LIST = "by-election", ["Amina Example", "Brian Example", "Not Onballot"]
STATION = "004019009403001"
problems: list[str] = []


def put(kind: str, rows: Any) -> None:
    """What the scraper sends."""
    with tx() as c:
        apply_change(c, ELECTION, kind, rows)


def load_lists() -> None:
    put("counties", [{"code": "004", "name": "Tana River"}])
    put("constituencies", [{"code": "019", "name": "Bura", "county_code": "004"}])
    put("wards", [{"code": "0094", "name": "Chewele", "constituency_code": "019"}])
    put("polling-stations", [{"code": STATION, "ward_code": "0094", "centre_code": "030", "centre_name": "Example Primary School",
                              "stream": 1, "registered_voters": 500}])
    put("seats", [{"office": "mca", "area_kind": "ward", "area_code": "0094", "form_type": "36A"},
                  {"office": "mp", "area_kind": "constituency", "area_code": "019", "form_type": "35A"}])
    put("candidates", [{"office": o, "area_code": a, "ballot_order": n, "name": name} for o, a in (("mca", "0094"), ("mp", "019"))
                       for n, name in enumerate(LIST if o == "mca" else LIST[:2], 1)])


def form() -> bytes:
    """A form as a PDF, which is what IEBC publishes."""
    page = np.full((1400, 1000, 3), 255, np.uint8)
    for n, text in enumerate(["FORM 36A (made up)", "", *(f"{n}. {name}" for n, name in enumerate(LIST[:2], 1))]):
        cv2.putText(page, text, (80, 150 + n * 110), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 3)
    pdf, out = pdfium.PdfDocument.new(), io.BytesIO()
    image = pdfium.PdfImage.new(pdf)
    image.load_jpeg(io.BytesIO(cv2.imencode(".jpg", page)[1].tobytes()))
    image.set_matrix(pdfium.PdfMatrix().scale(500, 700))
    sheet = pdf.new_page(500, 700)
    sheet.insert_obj(image)
    sheet.gen_content()
    pdf.save(out)
    return out.getvalue()


def look(page: Page, name: str) -> None:
    for width in (360, 768, 1280):
        for scheme in ("light", "dark"):
            page.set_viewport_size({"width": width, "height": 800})
            page.emulate_media(color_scheme=scheme)  # type: ignore[arg-type]
            page.wait_for_load_state("networkidle")
            wide = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            low = page.evaluate("""() => [...document.querySelectorAll('main button, main .button')].filter((b) => b.offsetHeight
                && b.offsetHeight < 52).map((b) => b.textContent)""")
            if wide > 0 or low:
                problems.append(f"{name} {width}: {wide} too wide, low buttons {low}")
            page.screenshot(path=OUT / f"{name}-{width}-{scheme}.png", full_page=True)
    page.emulate_media(color_scheme="light")
    page.set_viewport_size({"width": 360, "height": 740})


def reason(page: Page, button: str) -> None:
    page.get_by_label("Reason (everyone will see this)").fill("Trying the page with made-up data")
    page.get_by_role("dialog").get_by_role("button", name=button, exact=True).click()


def opening(page: Page) -> None:
    page.goto(f"{SITE}/admin#invite={invite('admin-one', 'admin')}")
    page.get_by_role("button", name="Create a passkey").click()
    page.get_by_role("link", name="Elections", exact=True).click()
    page.get_by_role("link", name="Set up").click()
    expect(page.get_by_text("No election data loaded")).to_be_visible()
    look(page, "1-empty")
    expect(page.get_by_role("button", name="Open election")).to_have_count(0)
    load_lists()
    ingest(form(), "https://forms.iebc.or.ke/x/F36A-004-019-0094-030-01.PDF", datetime.now(UTC), CLIENT, ELECTION)
    page.reload()
    expect(page.get_by_text("2 seats left to check")).to_be_visible()
    look(page, "2-steps")

    page.get_by_role("link", name="Do this").first.click()
    look(page, "3-areas")
    for kind in ("Counties", "Constituencies", "Wards"):
        page.get_by_label(kind, exact=True).fill("1")
    page.get_by_role("button", name="Save").click()
    reason(page, "Save")
    expect(page.get_by_text("Saved.")).to_be_visible()
    page.get_by_role("link", name="Back to the steps").click()

    page.get_by_role("link", name="Do this").click()
    seat = page.get_by_role("heading", level=2)
    if "Chewele" not in seat.inner_text():
        page.get_by_role("button", name="Next seat").click()
    expect(seat).to_contain_text("Chewele")
    expect(page.locator(".form-page img")).to_be_visible()
    page.wait_for_function("document.querySelector('.form-page img').naturalWidth > 100")
    page.get_by_text("The list is wrong").click()
    look(page, "4-order")
    page.locator(".switch", has_text="Not Onballot").get_by_role("button", name="Remove").click()
    reason(page, "Remove")
    expect(page.get_by_text("Not Onballot is removed.")).to_be_visible()
    expect(page.locator(".ballot li")).to_have_count(2)
    page.get_by_role("button", name="Same order as the form").click()
    expect(page.get_by_text("1 seat left to check")).to_be_visible()
    look(page, "5-order-without-form")
    page.get_by_role("link", name="Back to the steps").click()
    expect(page.get_by_text("1 seat stays closed until you check its candidates.")).to_be_visible()
    look(page, "6-ready")
    page.get_by_role("button", name="Open election").click()
    reason(page, "Open")
    expect(page.get_by_text("The election is open.")).to_be_visible()
    seats = "SELECT s.office::text, s.opened_at IS NOT NULL AS open FROM seats s JOIN elections e ON e.id = election_id AND e.status = 'open' ORDER BY 1"
    with tx() as c:
        assert c.execute(seats).fetchall() == [{"office": "mca", "open": True}, {"office": "mp", "open": False}]

    page.get_by_role("link", name="All elections").click()
    look(page, "7-closed-seat")
    page.get_by_role("link", name="Look").click()
    expect(page.get_by_role("heading", level=2)).to_contain_text("Bura")
    page.get_by_role("button", name="The order is right").click()
    reason(page, "The order is right")
    expect(page.get_by_text("Every seat is checked")).to_be_visible()
    with tx() as c:
        assert [r["open"] for r in c.execute(seats)] == [True, True]


def after(page: Page) -> None:
    """The other new parts: a waiting change, asking people, maintenance, and files that differ from IEBC's site."""
    with tx() as c:
        c.execute("UPDATE form_versions SET votes_status = 'preprocessed'")
        v = c.execute("SELECT id FROM form_versions").fetchone()
        assert v
        audit(c, "system", "source_question", {"version_id": v["id"], "source_url": "https://forms.iebc.or.ke/x/F36A.PDF", "question": "x"})
        rows = [{"code": STATION, "ward_code": "0094", "centre_code": "030", "centre_name": "Example Primary School", "stream": 1, "registered_voters": 650},
                {"code": "004019009403002", "ward_code": "0094", "centre_code": "030", "centre_name": "Example Primary School", "stream": 2, "registered_voters": 80}]
        c.execute("INSERT INTO setup_changes (election_id, kind, payload, sent_by) VALUES (%s, 'polling-stations', %s, 'collector')",
                  (ELECTION, Jsonb(rows)))
    page.goto(f"{SITE}/admin?page=elections")
    look(page, "8-elections")
    page.get_by_role("button", name="Ask people").click()
    reason(page, "Ask people")
    expect(page.get_by_text("1 form went to volunteers.")).to_be_visible()
    page.get_by_role("link", name="Look").click()
    expect(page.locator(".old-new")).to_contain_text("650")
    look(page, "9-change")
    page.get_by_role("button", name="Approve").click()
    reason(page, "Approve")
    expect(page.get_by_text("Change approved.").first).to_be_visible()
    page.goto(f"{SITE}/admin")
    expect(page.get_by_role("link", name="IEBC’s copy")).to_be_visible()
    look(page, "10-now")
    page.get_by_role("link", name="Settings", exact=True).click()
    for old, new in (("off", "on"), ("on", "off")):
        expect(page.locator(".switch b", has_text=f"Maintenance: {old}")).to_be_visible()
        page.locator(".switch", has_text="Maintenance").get_by_role("button").click()
        reason(page, f"Switch {new}")
        expect(page.locator(".message", has_text=f"Maintenance: {new}")).to_be_visible()
    look(page, "11-settings")


with psycopg.connect(f"{SERVER}/postgres", autocommit=True) as server:
    server.execute(f'DROP DATABASE IF EXISTS "{NAME}" WITH (FORCE)')
    server.execute(f'CREATE DATABASE "{NAME}"')
make_tables()
CLIENT = create("collector")[0]
put("election", {"name": "Example by-election", "held_on": "2027-08-10"})
OUT.mkdir(parents=True, exist_ok=True)
api = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"])
try:
    for _ in range(60):
        try:
            urllib.request.urlopen(f"{SITE}/healthz")
            break
        except OSError:
            time.sleep(0.5)
    with sync_playwright() as p:
        context = p.chromium.launch(channel="chrome", headless=True).new_context(viewport={"width": 360, "height": 740})
        page = context.new_page()
        page.set_default_timeout(15000)
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.on("console", lambda m: problems.append(m.text) if m.type == "error" and "401" not in m.text else None)
        device = context.new_cdp_session(page)
        device.send("WebAuthn.enable")
        device.send("WebAuthn.addVirtualAuthenticator", {"options": {
            "protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True, "isUserVerified": True}})
        for work in (opening, after):
            try:
                work(page)
                print("ok  ", work.__name__)
            except Exception as e:  # noqa: BLE001 - say where it stopped, with a picture
                page.screenshot(path=OUT / "stopped.png", full_page=True)
                problems.append(f"{work.__name__}: {str(e)[:700]}")
                break
finally:
    api.terminate()
print("\n".join(problems) or "No problems found.")
sys.exit(bool(problems))
