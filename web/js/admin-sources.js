// Admin: files of ours that differ from what IEBC's site has, found by app/recheck.py.
import { h, t, webLink, when } from "./common.js";

export function sourcesPart(questions) {
  if (!questions.length) return null;
  return h("section", {}, h("h2", {}, t("admin.sources")), h("ul", { class: "rows" }, questions.map((q) => h("li", { class: "block" },
    h("p", {}, q.action === "source_mismatch" ? h("b", {}, t("admin.source_stopped")) : t("admin.source_question")),
    h("p", { class: "soft" }, when(q.at)),
    h("p", { class: "files" }, q.form_id && h("a", { class: "tap", href: `/form/${encodeURIComponent(q.form_id)}` }, t("admin.our_file")), " ",
      webLink(q.detail.source_url) && h("a", { class: "tap", href: webLink(q.detail.source_url), target: "_blank", rel: "noopener noreferrer" }, t("admin.their_file")))))));
}
