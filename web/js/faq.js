import { $, h, openElections, t } from "./common.js";
import { drawn } from "./pen.js";

document.querySelectorAll(".pic[data-value]").forEach((pic) => pic.append(drawn(Number(pic.dataset.value), { hidden: true })));

/** A link such as /faq#tallied opens that answer. */
function openAnswer() {
  const answer = location.hash.length > 1 && document.getElementById(location.hash.slice(1));
  if (answer?.tagName !== "DETAILS") return;
  answer.open = true;
  answer.scrollIntoView();
  $("summary", answer).focus({ preventScroll: true });
}
addEventListener("hashchange", openAnswer);
openAnswer();

// Links to the full results of each election. Last, because on slow data the list can take long. The page is still useful if this fails.
openElections().then((elections) => {
  $("#csv").append(...elections.map((e) => h("li", {}, h("a", { class: "tap", href: `/exports/${encodeURIComponent(e.id)}.csv` }, t("how.csv", { name: e.name })))));
}).catch(() => {}); // the fixed links above stay
