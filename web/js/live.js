// Keeps an open page up to date without disturbing whoever reads it. Made to stay open for a whole election night.
import { api, ApiError } from "./common.js";
import { listen } from "./stream.js";

const MINUTE = 60000, STILL = 4000, SELDOM = [9, 10];
const calm = matchMedia("(prefers-reduced-motion: reduce)");

/** Keeps the page new while somebody can see it. With a `stream`, it hears of new results and then calls `check(number, news)`.
    When they did not come along, that is after a random time, so that all phones do not ask at once. Without a stream it calls
    `check` every POLL_SECONDS of the server's .env, and every 10 minutes when little more is expected. After a failure it
    waits longer each time, up to 10 minutes.
    `check` gives { finished, number, more }: the number of the results shown, and whether to ask again soon anyway. */
export function keepUp(check, { finished, number = 0, more = false }, stream) {
  let often = [2, 2.2], known = false, news = null; // minutes, until /config has said it
  let timer, busy = false, failed = 0, late = 0, fresh = Date.now(), wait = finished ? SELDOM : null, least = 0, due = 0;
  let shown = number, heard = number;
  const live = stream && globalThis.EventSource && !navigator.connection?.saveData && listen(stream, (to, spread, sent) => {
    if (to <= heard) return;
    heard = to;
    late = 0;
    news = sent;
    if (!busy && !failed) after(news ? 0 : Math.random() * spread * 1000);
  }, plan);
  const after = (time) => { clearTimeout(timer); due = Date.now() + time; timer = setTimeout(run, time); };
  function plan() { // when to ask next
    if (busy) return;
    if ((failed || heard > shown) && due > Date.now()) { after(due - Date.now()); return; } // a stream that comes and goes puts nothing off
    if (live?.works() && !failed && heard <= shown && !more) { clearTimeout(timer); return; }
    const [from, to] = wait ?? often, usual = Math.max(least, MINUTE * (from + Math.random() * (to - from)));
    if (failed || heard <= shown) after(usual);
    else after(Math.min(usual, (1 + Math.random()) * 6000 * 2 ** late++)); // the last answer was still an older copy
  }
  async function run() {
    clearTimeout(timer);
    if (busy || document.hidden) return;
    busy = true;
    least = due = 0;
    try {
      if (!known && !live?.works()) { // only a page without a stream needs it
        const { poll_seconds: seconds } = await api("/config");
        often = [seconds / 60, seconds / 55];
        known = true;
      }
      const sent = news;
      news = null;
      const got = await check(heard, sent);
      wait = got.finished ? SELDOM : null;
      ({ number: shown = 0, more } = got);
      if (got.finished) live?.stop(); else live?.start();
      failed = 0;
      fresh = Date.now();
    } catch (error) { // the last numbers stay, with their time
      if (!(error instanceof ApiError)) console.error(error);
      failed += 1;
      const most = Math.min(10, 2 ** (failed + 1));
      wait = [most / 2, most];
      least = (error.retryAfter ?? 0) * 1000;
    }
    busy = false;
    if (!document.hidden) plan();
  }
  const back = (time) => { // `time`: up to so many milliseconds later
    if (document.hidden) clearTimeout(timer);
    else if (!least && !busy && Math.abs(Date.now() - fresh) > MINUTE) after(Math.random() * time);
    else plan();
  };
  document.addEventListener("visibilitychange", () => back(0));
  addEventListener("online", () => back(5000)); // a whole network may come back at once
  if (!finished) live?.start();
  plan();
}

let touched = -Infinity, held = false, finger = null;
for (const what of ["touchstart", "touchmove", "touchend", "touchcancel", "pointerdown", "wheel", "keydown", "scroll", "selectionchange"]) {
  document.addEventListener(what, (event) => {
    touched = performance.now();
    if (event.touches) held = event.touches.length > 0;
    finger = event.touches?.[0]?.clientY ?? finger;
  }, { passive: true, capture: true });
}

/** Waits until nobody has touched, scrolled or typed for a few seconds. Selected text gets two minutes. */
export async function quiet() {
  const start = performance.now();
  for (;;) {
    const now = performance.now(), left = touched + STILL - now;
    const selecting = !(getSelection()?.isCollapsed ?? true) && now - start < 2 * MINUTE;
    if (document.hidden || (!held && !selecting && left <= 0)) return;
    await new Promise((done) => { setTimeout(done, Math.max(left, 500)); });
  }
}

/** Do all `changes` at once, and keep what the person is reading where it is on the screen. */
export function inPlace(changes) {
  const at = document.elementFromPoint(innerWidth / 2, Math.min(finger ?? innerHeight / 2, innerHeight - 1))?.closest("tr, li, p, h2, section, svg, footer");
  const before = scrollY > 0 && at ? at.getBoundingClientRect().top : null, root = document.documentElement;
  root.style.overflowAnchor = "none"; // or the browser corrects it a second time
  changes();
  if (before !== null && at.isConnected) scrollBy({ top: at.getBoundingClientRect().top - before, behavior: "instant" });
  requestAnimationFrame(() => { root.style.overflowAnchor = ""; });
}

/** Make the children of `old` like `fresh`, touching only what differs. What the person opened stays open, and focus stays. */
export function change(old, ...fresh) {
  const wanted = fresh.flat(Infinity).filter(Boolean), there = [...old.childNodes];
  wanted.forEach((b, i) => (there[i] ? alike(there[i], b) : old.append(b)));
  there.slice(wanted.length).forEach((a) => a.remove());
}
function alike(a, b) {
  if (a.isEqualNode(b)) return;
  if (a.nodeName !== b.nodeName || a.nodeName === "svg") { const box = a.parentElement; a.replaceWith(b); notice(box); return; }
  if (a.nodeType !== Node.ELEMENT_NODE) { a.data = b.data; notice(a.parentElement); return; }
  const own = ["open", "style"]; // what the person did stays, and so does a class that only the page's own state gave
  for (const { name } of [...a.attributes]) if (!b.hasAttribute(name) && ![...own, "class"].includes(name)) a.removeAttribute(name);
  for (const { name, value } of b.attributes) if (!own.includes(name) && a.getAttribute(name) !== value) a.setAttribute(name, value);
  if (a.style.cssText !== b.style.cssText) a.style.cssText = b.style.cssText; // the policy allows this, not the attribute
  change(a, [...b.childNodes]);
}
/** A short quiet colour behind a number that changed. */
function notice(node) {
  const box = node?.closest(".big, .gap, .all tr:not(.spread) td");
  if (!box || calm.matches || box.getAnimations().length) return;
  box.animate([{ backgroundColor: getComputedStyle(box).getPropertyValue("--pale") }, { backgroundColor: "transparent" }], { duration: 2000, easing: "ease-in" });
}
