// The numbers on one form: the votes for each candidate, and apart from them the totals.
import { fieldName, h, num, t, valueText, writtenAs } from "./common.js";
import { ring } from "./pen.js";
import { percent } from "./turnout.js";

export const votes = (form) => form.votes.map((v) => ({ field: v.candidate, label: v.name ?? fieldName(v.candidate), cell: v, order: /\d+$/.exec(v.candidate)?.[0] }));

/** The totals, not in the order of the paper but so that they read well. The paper has the valid total twice: it is shown
    once when both say the same. `plain` numbers are worked out, not read from the paper; while people read the total they would give it away. */
export function totals(form) {
  const { registered, rejected, objected, disputed, valid } = form.counts ?? {}, total = form.total_valid_votes;
  const row = (field, cell, label = fieldName(field)) => cell && { field, label, cell };
  const known = (cell) => cell && cell.mark !== "being_checked";
  const same = known(total) && known(valid) && total.mark === "written" && total.value === valid.value;
  return [
    known(registered) || !form.station?.registered_voters ? row("registered", registered)
      : { label: t("field.registered_listed"), plain: num(form.station.registered_voters) },
    known(total) && typeof form.voted === "number" && { label: t("turnout.voted"), plain: num(form.voted) },
    known(total) && typeof form.turnout === "number" && { label: t("turnout.percent"), plain: `${percent(form.turnout)}%` },
    ...(same ? [row("total", total, t("field.valid_once"))] : [row("total", total), row("valid", valid)]),
    total?.mark === "written" && valid?.mark === "written" && !same && { note: t("form.totals_differ") },
    row("rejected", rejected), row("objected", objected), row("disputed", disputed),
  ].filter(Boolean);
}

export const numberLists = (form, hidden) => h("div", {},
  h("h2", {}, t("field.votes_title")), h("ul", { class: "numbers" }, votes(form).map((row) => numberRow(row, hidden))),
  h("section", { class: "totals panel" }, h("h2", {}, t("field.totals_title")),
    h("ul", { class: "numbers" }, totals(form).map((row) => (row.note ? h("li", { class: "note" }, row.note) : numberRow(row, hidden))))));

/** What the officer wrote, as AI read it. Nothing when it was not read, or when a number of the form is still being asked about. */
export const remarks = (said) => said && h("section", { class: "said" }, h("h2", {}, t("remarks.title")),
  h("p", { class: "remarks" }, said.mark === "written" ? said.text : t(said.mark === "unreadable" ? "remarks.unreadable" : "remarks.none")),
  said.mark !== "unreadable" && h("p", { class: "soft" }, t("remarks.by_ai")));

/** One number, and whether a reviewer decided it. Never how many people confirmed it.
    A number that is being checked is not sent by the API, so there is nothing to give away here. */
function numberRow({ field, label, cell, order, plain }, hidden) {
  if (plain) return h("li", {}, h("span", { class: "who" }, label), h("span", { class: "number" }, plain));
  const checking = !cell || cell.mark === "being_checked";
  const written = writtenAs(cell);
  const total = field === "total" || field === "valid"; // nobody signs for a sum
  const under = !total && cell?.settled_by === "reviewer" && t("form.reviewer");
  const number = order && h("span", { class: "order", "aria-hidden": "true" }, order, !hidden && (checking || cell.under_review) && ring());
  if (checking && hidden) {
    return h("li", {}, number, h("span", { class: "who" }, label), h("span", { class: "place" }));
  }
  return h("li", { class: checking || cell.under_review ? "now" : null },
    number,
    h("span", { class: "who" }, label,
      checking ? h("b", {}, t("status.checking")) : cell.under_review && h("b", {}, t("status.review")),
      written && h("span", { class: "soft" }, t("form.written_as", { text: written }))),
    !checking && (cell.mark === "written"
      ? h("span", { class: "read" }, h("span", { class: "number" }, valueText(cell)), under && h("span", { class: "by" }, under))
      : h("span", { class: "words" }, valueText(cell))));
}
