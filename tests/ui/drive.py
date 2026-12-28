"""Open every page in a real browser at three sizes, light and dark, then try every flow. Needs tests/ui/fake_api.py running.
Run with a Python that has Playwright: python tests/ui/drive.py OUT_FOLDER [http://localhost:58110] [pages|flows]"""
import sys

import flows as _flows  # noqa: F401 - importing them fills FLOWS
import flows_forms as _forms  # noqa: F401
import flows_help as _help  # noqa: F401
import flows_joining as _joining  # noqa: F401
import flows_leaders as _leaders  # noqa: F401
import flows_live as _live  # noqa: F401
import flows_next as _next  # noqa: F401
import flows_old as _old  # noqa: F401
import flows_pages as _pages  # noqa: F401
import flows_reward as _reward  # noqa: F401
import flows_share as _share  # noqa: F401
import flows_spread as _spread  # noqa: F401
from browser import BASE, FLOWS, OUT, fake, fits, no_codes, problems, settled, watch, where
from playwright.sync_api import Browser, sync_playwright

PART = sys.argv[3] if len(sys.argv) > 3 else "all"
PAGES = {
    "home": "/", "county": "/2027/president/mfano", "ward": "/2027/mca/mfano/mfano-north/kijiji",
    "choose": "/2027/mca", "by-election": "/by-election-2026-11/mca", "find": "/find", "search": "/find?q=school", "nothing-found": "/find?q=zzz",
    "area-404": "/2027/president/nowhere", "station": "/station/2", "station-missing": "/station/12", "station-not-usable": "/station/8",
    "form": "/form/frm_1", "form-checking": "/form/frm_2", "form-review": "/form/frm_4", "form-not-usable": "/form/frm_8",
    "form-derived": "/form/frm_b", "form-404": "/form/none", "compare": "/compare/frm_b", "help": "/help", "review-signed-out": "/review", "names-signed-out": "/names",
    "faq": "/faq", "leaderboard": "/leaderboard", "corrections": "/corrections", "downloads": "/downloads",
}


def pages(browser: Browser) -> None:
    for width in (360, 768, 1280):
        for scheme in ("light", "dark"):
            context = browser.new_context(viewport={"width": width, "height": 740 if width == 360 else 900}, color_scheme=scheme)
            for name, path in PAGES.items():
                page = context.new_page()
                at = f"{name}-{width}-{scheme}"
                watch(page, at, (404, 401) if name in ("form-404", "area-404", "review-signed-out", "names-signed-out") else ())
                page.goto(BASE + path)
                settled(page)
                fits(page, at)
                no_codes(page, at)
                page.screenshot(path=OUT / f"{at}.png", full_page=True)
                page.close()
            context.close()


def weight(browser: Browser) -> None:
    """Bytes sent for each page as a phone opens it, without photos. A wide screen loads the map at once, about 14 KB more."""
    for name in ("home", "form-review", "compare", "help"):
        context = browser.new_context(viewport={"width": 360, "height": 640})
        page = context.new_page()
        sizes: list[int] = []
        page.on("requestfinished", lambda r, sizes=sizes: sizes.append(0 if "image/jpeg" in str(r.response().headers.get("content-type")) else
                                                          r.sizes()["responseBodySize"] + r.sizes()["responseHeadersSize"]))
        page.goto(BASE + PAGES[name])
        settled(page)
        print(f"  {name}: {sum(sizes) / 1000:.1f} KB without photos, {len(sizes)} requests")
        if sum(sizes) > 100_000:
            problems.append(f"{name} is over 100 KB")
        context.close()


def flows(browser: Browser) -> None:
    for f in FLOWS:
        for width, height in ((360, 640), (1280, 850)):
            fake("/normal", "POST")
            context = browser.new_context(viewport={"width": width, "height": height}, has_touch=width == 360)
            context.set_default_timeout(8000)
            page = context.new_page()
            watch(page, f.__name__, (401, 403, 404, 409, 422, 429, 503))
            where["folder"] = OUT / str(width)
            where["folder"].mkdir(exist_ok=True)
            try:
                f(context, page)
                print(f"  ok   {f.__name__} at {width}")
            except Exception as error:  # noqa: BLE001 - one broken flow must not hide the others
                problems.append(f"{f.__name__} at {width}: {str(error)[:300]}")
                print(f"  FAIL {f.__name__} at {width}")
                page.screenshot(path=where["folder"] / f"FAIL-{f.__name__}.png")
            context.close()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        if PART in ("all", "pages"):
            pages(browser)
            weight(browser)
        if PART in ("all", "flows"):
            flows(browser)
        browser.close()
    print("\n".join(problems) or "No problems found.")
    sys.exit(bool(problems))


if __name__ == "__main__":
    main()
