"""Part of drive_real.py: a reviewer looks at the decisions they made and corrects one."""
from collections.abc import Callable

from playwright.sync_api import Page, expect


def correct_a_decision(page: Page, look: Callable[[Page, str], None]) -> None:
    page.get_by_role("button", name="Past decisions").click()
    expect(page.get_by_text("148", exact=True)).to_be_visible()
    look(page, "decided-list")
    page.get_by_role("button", name="Correct").first.click()
    expect(page.get_by_text("Decided before:")).to_be_visible()
    page.get_by_role("button", name="Save correction").click()
    page.locator(".entry input").fill("149")
    page.get_by_label("Why (everyone will see this)").fill("I read the last digit wrong.")
    look(page, "decided-correct")
    page.get_by_role("button", name="Save correction").click()
    expect(page.get_by_text("Your correction is public.").or_(page.get_by_text("Another reviewer must decide"))).to_be_visible()
    look(page, "decided-saved")
    page.get_by_role("button", name="Back to reviewing").click()
