import { $, api, fieldName, h, lastPart, load, message, num, openPhoto, query, show, t, titled, valueText } from "./common.js";
import { samePlace } from "./back.js";
import { marksList, wrongButton } from "./report.js";
import FORMS from "../text/en/forms.js";
import { addText } from "./text.js";

addText(FORMS);
const box = $("#compare");
const ORDER = ["differs", "row_missing", "station_not_listed", "station_form_missing", "not_settled_yet", "filled_in", "matches"];

load(box, async () => {
  const id = lastPart();
  const [form, rows] = await Promise.all([api(`/forms/${encodeURIComponent(id)}`), allRows(id)]);
  const count = (result) => rows.filter((r) => r.result === result).length;
  const place = form.area?.name ?? t("compare.this_area");
  const different = rows.filter((r) => r.result !== "matches").sort((a, b) => ORDER.indexOf(a.result) - ORDER.indexOf(b.result));
  const same = rows.filter((r) => r.result === "matches");
  const names = Object.fromEntries((form.votes ?? []).map((v) => [v.candidate, v.name]));
  titled(`${t("form.name", { type: form.form_type })}, ${place}`);
  const label = t("form.photo_of", { type: form.form_type, place }), large = () => openPhoto(`/files/derived/${form.image.sha256}/page.jpg`, label);
  const picture = form.image?.url && h("img", { src: `/files/derived/${form.image.sha256}/small.jpg`, alt: label, loading: "lazy", onerror: () => beside.remove() }); // loaded only where it is shown
  const beside = picture && h("div", { class: "beside wide-only" }, h("button", { type: "button", class: "sheet-photo", onclick: large }, picture));
  show(box, h("div", { class: beside ? "sides photo late" : null }, h("div", {},
    h("h1", {}, t("compare.title", { area: place })),
    h("p", { class: "lead" }, t("compare.about", { n: rows.filter((r) => r.result !== "row_missing").length })),
    h("p", { class: "actions" }, form.image?.url && h("button", { type: "button", onclick: large }, t("compare.photo", { type: form.form_type })),
      h("a", { class: "button", href: `/form/${encodeURIComponent(id)}` }, t("compare.about_form")),
      form.votes_status !== "not_usable" && wrongButton(form.version)),
    form.image?.url && h("p", {}, h("a", { class: "tap", href: form.image.url }, t("form.original"))),
    form.votes_status === "not_usable" && message(t("form.reason", { reason: form.not_usable_reason }), "bad"),
    marksList(form.marks, (field) => names[field] ?? fieldName(field)),
    h("dl", { class: "figures panel" }, ORDER.filter(count).map((r) => h("div", {}, h("dt", {}, t(`compare.${r}`)), h("dd", {}, num(count(r))))))),
    beside,
    h("div", {}, h("h2", {}, t("compare.look")), different.some((r) => r.result === "differs") && h("p", {}, t("compare.we_count")),
    different.length ? h("ol", { class: "compare" }, different.map((r) => row(r, form, names))) : message(t("compare.all_same")),
    same.length > 0 && h("details", {}, h("summary", {}, t("compare.same_rows", { n: same.length })), h("ol", { class: "compare" }, same.map((r) => row(r, form, names)))))));
  samePlace();
});

async function allRows(id) {
  const rows = [];
  let cursor = "";
  do {
    const reply = await api(`/forms/${encodeURIComponent(id)}/comparison?${query({ cursor })}`);
    rows.push(...reply.rows.map((r) => (r.differing.includes("row_missing") ? { ...r, result: "row_missing" } : r)));
    cursor = reply.next_cursor;
  } while (cursor);
  const names = rows.map((r) => r.station?.name);
  return rows.map((r) => ({ ...r, shared: names.indexOf(r.station?.name) !== names.lastIndexOf(r.station?.name) }));
}

function row(r, form, names) {
  const fields = r.result === "differs" ? r.differing : [];
  const station = !r.station ? t("compare.unknown") : r.shared ? `${r.station.name}, ${t("compare.stream", { n: r.station.stream })}` : r.station.name;
  return h("li", {},
    h("h3", {}, station),
    h("p", { class: "result" }, t(`compare.${r.result}`)),
    fields.length > 0 && h("div", { class: "table" }, h("table", {},
      h("caption", { class: "hide-text" }, t("compare.table", { name: station })),
      h("thead", {}, h("tr", {}, h("th", { scope: "col" }, t("compare.number")), h("th", { scope: "col", class: "n" }, t("compare.station_says")), h("th", { scope: "col", class: "n" }, t("form.name", { type: form.form_type })))),
      h("tbody", {}, fields.map((f) => h("tr", {},
        h("td", {}, names[f] ?? fieldName(f)), h("td", { class: "n" }, h("b", {}, valueText(r.ours?.[f]))), h("td", { class: "n" }, h("b", {}, valueText(r.cells?.[f])))))))),
    r.station_form_id && h("p", {}, h("a", { href: `/form/${encodeURIComponent(r.station_form_id)}` }, t("compare.see"))));
}
