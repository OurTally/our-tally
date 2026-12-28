// A phone short of memory forgets the page. Going back, or loading it again, then returns to the same place in it.
const key = () => `place ${location.href}`;
const parts = () => [...document.querySelectorAll("main details:not(.seat)")];
let before = null;
try {
  if (["back_forward", "reload"].includes(performance.getEntriesByType("navigation")[0]?.type)) before = JSON.parse(sessionStorage.getItem(key()));
} catch { /* storage is off */ }

/** How many rows were showing, "Show more" included. 0 when nobody is coming back. */
export const rowsBefore = Math.min(200, before?.rows ?? 0);

addEventListener("pagehide", () => {
  const rows = [...document.querySelectorAll("main .rows > li")].filter((li) => li.offsetParent).length;
  try { sessionStorage.setItem(key(), JSON.stringify({ y: scrollY, open: parts().map((d) => d.open), rows })); } catch { /* storage is off */ }
});

/** Call this once the page is drawn. */
export function samePlace() {
  if (!before) return;
  parts().forEach((d, i) => { d.open = before.open[i] ?? d.open; });
  scrollTo(0, before.y);
}
