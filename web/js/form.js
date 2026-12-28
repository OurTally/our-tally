import {
  $, api, fieldName, flagName, formStatus, h, list, load, message, officeName, openPhoto, show, t, valueText, webLink, when,
} from "./common.js";
import { numberLists, remarks, totals, votes } from "./form-numbers.js";
import { marksList, withoutCodes, wrongButton } from "./report.js";
import FORMS from "../text/en/forms.js";
import { samePlace } from "./back.js";
import { store } from "./store.js";
import { addText } from "./text.js";

addText(FORMS);
const box = $("#form");
const usable = (form) => form.votes_status !== "not_usable";

load(box, async () => {
  const form = await api(`/forms/${encodeURIComponent(box.dataset.id)}`);
  const rows = [...votes(form), ...totals(form)];
  const place = form.station?.name ?? form.area?.name ?? t("form.name", { type: form.form_type });
  const title = t("form.title", { type: form.form_type, seat: officeName(form.seat) });
  const label = t("form.photo_of", { type: form.form_type, place });
  const derived = !/A$/.test(form.form_type);
  const hidden = form.votes.length > 0 && form.votes.every((v) => v.mark === "being_checked");
  const reading = form.votes_status === "needs_people";
  const story = h("div");
  const changes = h("details", {}, h("summary", {}, t("form.history")),
    marksList(form.marks, (field) => rows.find((r) => r.field === field)?.label ?? fieldName(field)), story);
  changes.addEventListener("toggle", () => { if (changes.open && !story.hasChildNodes()) load(story, () => history(story, form)); });
  const again = store.get("admin", false) && usable(form) && !derived && h("div");
  if (again) import("./retally.js").then((x) => show(again, x.retallyButton(form.version)), console.error);
  show(box, h("div", { class: "sides photo" }, h("div", {},
    h("h1", {}, place),
    h("p", { class: "under-title" }, [title, form.station?.streams > 1 && t("station.stream_of", { n: form.station.stream, all: form.station.streams })].filter(Boolean).join(". ")),
    usable(form) && (form.compared ? h("p", {}, t("form.compared")) : h("p", { class: "state" }, formStatus(form.votes_status))),
    reading && h("p", {}, t(form.with_reviewer ? "form.with_reviewer" : "form.ai_unsure")),
    reading && !form.with_reviewer && h("p", {}, h("a", { class: "tap", href: "/help" }, t("menu.help"))),
    !usable(form)
      ? h("div", { class: "message bad" }, h("p", {}, t("form.not_usable")), h("p", {}, t("form.reason", { reason: form.not_usable_reason })))
      : !form.tallied && !reading && !form.compared && message(t("form.not_counted")),
    form.flags?.length > 0 && h("ul", { class: "flags", "aria-label": t("form.noticed") }, form.flags.map((f) => h("li", {}, flagName(f, form.tallied)))),
    derived && h("p", { class: "actions" }, h("a", { class: "button main", href: `/compare/${encodeURIComponent(form.id)}` }, t("form.compare")))),
    h("div", { class: "beside" }, photo(form, label),
      !form.counts?.registered && form.station?.registered_voters > 0 && h("p", {}, t("station.voters", { n: form.station.registered_voters }))),
    h("div", { class: "then" }, !form.compared && [numberLists(form, hidden), remarks(form.remarks)], h("div", { class: "after-form" },
      h("div", { class: "actions" }, usable(form) && wrongButton(form.version, rows.filter((r) => r.field)), again),
      h("details", {}, h("summary", {}, t("form.source")),
        h("p", {}, t("form.fetched", { time: when(form.fetched_at) }), " ", webLink(form.source_url) && h("a", { href: form.source_url, rel: "noopener" }, t("form.at_iebc"))),
        h("p", {}, t("form.file_code"), " ", h("span", { class: "code" }, form.image?.sha256), h("br"), t("form.file_code_means"))),
      changes))));
  samePlace();
});

function photo(form, label) {
  const { url, sha256, media_type: type } = form.image;
  const copy = (name) => `/files/derived/${sha256}/${name}.jpg`;
  const pdf = type === "application/pdf"; // browsers cannot show a PDF as a picture
  let large = copy("page"); // the page has a small copy for slow phones; the large one loads only when somebody opens it
  const image = h("img", { src: copy("small"), alt: label });
  const button = h("button", { type: "button", class: "sheet-photo", onclick: () => openPhoto(large, label) }, image);
  const about = h("span", {}, t("form.our_copy"), " ");
  image.addEventListener("error", () => { // we have not made a small copy of this one yet
    if (!pdf) { large = url; about.remove(); }
    image.addEventListener("error", () => { about.remove(); button.replaceWith(message(t(pdf ? "form.no_picture" : "form.photo_failed"), "bad")); });
    image.src = large;
  }, { once: true });
  return [button, h("p", { class: "caption" }, about, h("a", { href: url }, t("form.original")))];
}

async function history(node, form) {
  const items = list(await api(`/forms/${encodeURIComponent(form.id)}/history`));
  const label = (field) => form.votes.find((v) => v.candidate === field)?.name ?? fieldName(field);
  const events = [];
  for (const item of items) { // numbers settled together are one event
    const last = events.at(-1);
    if (item.kind === "settled" && last?.kind === "settled" && last.at === item.at && last.text === item.text) Object.assign(last.values, item.values);
    else events.push({ ...item, values: { ...item.values } });
  }
  show(node, h("ol", { class: "story" }, events.map((e) => {
    const values = Object.entries(e.values).filter(([field]) => field !== "station"); // that one is a code
    return h("li", {},
      h("time", { datetime: e.at }, when(e.at)),
      h("p", {}, e.kind === "correction" && h("b", {}, `${label(e.field)}: `), withoutCodes(e.text)),
      e.old && e.new && e.field !== "station" && h("p", {}, t("form.before_now", { before: valueText(e.old), now: valueText(e.new) })),
      e.reason && h("p", {}, t("form.reason", { reason: withoutCodes(e.reason) })),
      values.length > 0 && h("details", {}, h("summary", {}, t("form.see_numbers", { n: values.length })),
        h("ul", {}, values.map(([field, cell]) => h("li", {}, `${label(field)}: `, h("b", {}, valueText(cell)))))),
      e.remarks && h("p", {}, e.remarks),
      e.kind === "file" && h("p", {}, h("a", { href: e.image_url }, t("form.open_file")), " ", h("span", { class: "code soft" }, e.sha256)));
  })));
}
