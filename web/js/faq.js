import { $ } from "./common.js";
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
