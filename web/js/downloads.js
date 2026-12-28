import { $, h, openElections, t } from "./common.js";

// The numbers of each election. The other links are on the page already, so it is still useful when this fails.
openElections().then((elections) => {
  $("#csv").append(...elections.map((e) => h("li", {}, h("a", { class: "tap", href: `/exports/${encodeURIComponent(e.id)}.csv` }, t("how.csv", { name: e.name })))));
}).catch(() => {});
