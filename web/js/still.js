// Between two numbers: the old one stays on the screen, pale, until the next one is complete. Then photo and box change together.
// From the answer until half a second after that change, no tap and no key does anything. Without this, a double tap or a slow
// finger would answer a number that nobody has read.
import { $, t } from "./common.js";
import { sign } from "./reward.js";

const work = $("#work");
let release = 0, slow = 0;
export const still = () => work.hasAttribute("data-still");

export function hold() {
  work.setAttribute("data-still", "");
  clearTimeout(release);
  clearTimeout(slow);
  slow = setTimeout(() => sign(60000, t("wait.next")), 1500);
}
/** Taps work again, with nothing new to read. */
export function letGo() {
  quiet();
  work.removeAttribute("data-still");
}
/** The next number is on the page. The half second counts from when it can be seen. */
export function shown() {
  quiet();
  work.setAttribute("data-still", "new");
  requestAnimationFrame(soon);
}
/** Still typing for the number before: wait for a pause, so that no half number is left in the box. */
export function typedTooSoon() {
  if (work.dataset.still === "new") soon();
}
function quiet() {
  clearTimeout(slow);
  clearTimeout(release);
  document.querySelector(".sign")?.remove();
}
function soon() {
  clearTimeout(release);
  release = setTimeout(() => work.removeAttribute("data-still"), 500);
}
for (const kind of ["click", "submit"]) work.addEventListener(kind, (event) => {
  if (!still()) return;
  event.preventDefault();
  event.stopPropagation();
}, true);
