// Admin: one setup change that waits for a decision. Every row, with what is stored now and what it would become.
import { api, h, sentence, t, when } from "./common.js";
import { askReason } from "./staff.js";

const SOME = 50; // rows shown at a time
const NAMES = ["name", "centre_name", "code", "office", "area_code", "ballot_order"]; // what a row is known by
const text = (v) => (v === null || v === undefined || v === "" ? t("admin.empty") : String(v));
const label = (key) => sentence(key);

function row(r) {
  const known = NAMES.filter((k) => r.new[k] !== undefined && r.new[k] !== null).map((k) => r.new[k]).join(" · ");
  const fields = Object.keys(r.new).filter((k) => !r.old || r.old[k] !== r.new[k]);
  return h("li", { class: "block" }, h("p", {}, h("b", {}, known), r.old === null && ` (${t("admin.new_row")})`),
    r.old === null ? null : h("dl", { class: "old-new" }, fields.map((k) => h("div", {}, h("dt", {}, label(k)),
      h("dd", {}, r.old && [h("s", {}, h("span", { class: "sr" }, t("admin.old")), text(r.old[k])), " → "], h("b", {}, h("span", { class: "sr" }, t("admin.new")), text(r.new[k])))))));
}

export async function changeScreen(id, again) {
  const path = `/admin/approvals/${encodeURIComponent(id)}`;
  const c = await api(path);
  const title = t("admin.rows", { n: c.rows.length, kind: sentence(c.kind.replaceAll("-", " ")), election: c.election_id });
  const waiting = c.state === "waiting";
  const rows = waiting ? c.rows.filter((r) => r.changed) : c.rows;
  const shown = h("ul", { class: "rows" }), more = h("button", { type: "button" });
  const add = () => {
    shown.append(...rows.slice(shown.children.length, shown.children.length + SOME).map(row));
    const left = rows.length - shown.children.length;
    more.hidden = left <= 0;
    more.textContent = t("admin.more_rows", { n: left });
  };
  more.addEventListener("click", add);
  add();
  const decide = (approve) => askReason(t(approve ? "admin.approve_title" : "admin.refuse_title"), title, t(approve ? "admin.approve" : "admin.refuse"), async (reason) => {
    await api(path, { method: "POST", body: { approve, reason } });
    await again(t(approve ? "admin.approved" : "admin.refused"));
  });
  return [h("h1", {}, title), h("p", { class: "soft" }, t("admin.sent_by", { who: c.sent_by, time: when(c.created_at) })),
    waiting ? rows.length < c.rows.length && h("p", {}, t("admin.same_rows", { n: c.rows.length - rows.length }))
      : h("p", {}, h("b", {}, t(c.state === "approved" ? "admin.approved" : "admin.refused")), ` ${c.reason ?? ""}`),
    waiting && h("div", { class: "actions" }, h("button", { type: "button", class: "main", onclick: () => decide(true) }, t("admin.approve")),
      h("button", { type: "button", onclick: () => decide(false) }, t("admin.refuse"))),
    shown, more];
}
