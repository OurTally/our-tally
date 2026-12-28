import { $, api, h, load, message, openPhoto, show, t, valueText, writtenAs } from "./common.js";
import { decidedLink } from "./decided.js";
import { underHeadings } from "./entries.js";
import FORMS from "../text/en/forms.js";
import HELP from "../text/en/help.js";
import { asStaff, mySessionsPart, namesLink, saveError } from "./staff.js";
import { addText } from "./text.js";

addText(HELP);
addText(FORMS);

const box = $("#review");
const MARKS = ["written", "blank", "dash_only", "unreadable"];

async function next(note) {
  const found = await api("/reviews/next", { method: "POST" });
  if (!found) {
    return show(box, h("h1", {}, t("staff.review")), note && message(note), h("p", { class: "lead" }, t("review.none")),
      h("p", { class: "actions" }, h("button", { type: "button", class: "main", onclick: () => load(box, () => next()) }, t("button.again"))), decidedLink(box, () => next()), namesLink(), mySessionsPart());
  }
  const path = `/reviews/${encodeURIComponent(found.id)}`;
  draw(path, await api(path), note);
}

/** People's answers are {field: value}. The same answer from several people is shown once, with how many gave it. */
function answersFor(answers, field) {
  const groups = new Map();
  for (const answer of answers) {
    const cell = answer[field];
    if (!cell) continue;
    const text = [valueText(cell), writtenAs(cell) && t("review.typed_as", { text: writtenAs(cell) })].filter(Boolean).join(", ");
    groups.set(text, (groups.get(text) ?? 0) + 1);
  }
  return [...groups].sort((a, b) => b[1] - a[1]).map(([text, n]) => h("li", {}, h("b", {}, text), `, ${t("count.people", { n })}`));
}

function draw(path, r, note) {
  const label = Object.fromEntries(r.fields.map((f) => [f.field, f.label]));
  const photo = h("div", { class: "beside" },
    r.close_up_url && h("div", { class: r.kind === "number" ? "close-up box" : "close-up", tabindex: "0", role: "region", "aria-label": t("review.close_up") }, picture(r.close_up_url, t("review.close_up"))),
    !r.close_up_url && h("button", { type: "button", class: "sheet-photo", onclick: () => openPhoto(r.whole_form_url, t("help.whole_photo")) }, picture(r.whole_form_url, t("help.whole_photo"))));
  const others = h("div", {}, h("p", {}, h("button", { type: "button", onclick: () => openPhoto(r.whole_form_url, t("help.whole_photo")) }, t("help.see_form"))),
    r.row && h("p", { class: "soft" }, t("review.row", { row: r.row })),
    r.other_form_url && h("div", {}, h("p", {}, t("review.other_form")),
      h("p", {}, h("button", { type: "button", onclick: () => openPhoto(r.other_form_url, t("review.other_photo")) }, t("review.see_other")))));
  const more = (title, ...content) => h("details", {}, h("summary", {}, t(title)), content);
  const facts = h("div", {}, more("review.typed", r.answers.length ? r.fields.map((f) => h("div", {}, h("h3", {}, f.label), h("ul", {}, answersFor(r.answers, f.field)))) : h("p", {}, t("review.no_answers"))),
    r.ai_recheck && more("review.ai",
      h("ul", {}, Object.entries(r.ai_recheck).map(([f, cell]) => h("li", {}, `${label[f] ?? f}: `, h("b", {}, valueText(cell)))))),
    r.flags.length > 0 && more("review.flags",
      h("ul", {}, r.flags.map((f) => h("li", {}, `${t(`problem.${f.problem}`)}: ${t("count.people", { n: f.count })}`)))),
    r.notes.length > 0 && more("review.notes",
      h("ul", {}, r.notes.map((n) => h("li", {}, h("b", {}, t(`problem.${n.problem}`)), n.note && `: ${n.note}`)))));
  show(box, note && message(note), h("h1", {}, t(`review.${r.reason !== "doubt" ? r.reason : r.answers.length ? "disagree" : "unclear"}`)), h("p", {}, t("review.first")),
    h("div", { class: "work sides photo" }, photo, h("div", {}, decision(path, r, others), facts)), decidedLink(box, () => next()), namesLink(), mySessionsPart());
  scrollTo(0, 0);
}

function picture(url, label) {
  const image = h("img", { src: url, alt: label });
  image.addEventListener("error", () => image.replaceWith(message(t("review.photo_failed"), "bad")));
  return image;
}

/** `others`: the buttons for the whole form. One number stands right under its photo, so both fit above a phone's keyboard. */
function decision(path, r, others) {
  const whole = r.kind === "whole_form";
  const digits = r.kind !== "detail";
  const rows = r.fields.map(({ field, label }) => {
    const input = h("input", { id: `d-${field}`, inputmode: digits ? "numeric" : null, autocomplete: "off", maxlength: "100" });
    const mark = h("select", { "aria-label": t("help.whole_box", { name: label }) }, MARKS.map((mark) => h("option", { value: mark }, t(`review.${mark}`))));
    mark.addEventListener("change", () => { input.disabled = mark.value !== "written"; if (input.disabled) input.value = ""; });
    return { field, label, input, mark };
  });
  const numbers = h("fieldset", {}, underHeadings(rows, (x) => h("div", { class: ["station", "detail"].includes(r.kind) ? "entry long" : "entry" }, h("label", { for: `d-${x.field}` }, x.label), x.input, x.mark)));
  const type = h("select", { id: "form-type" }, h("option", { value: "" }, t("review.choose")), ["34A", "35A", "36A", "37A", "38A", "39A"].map((name) => h("option", { value: name }, t("form.name", { type: name }))));
  const typeField = h("div", { class: "field", hidden: true }, h("label", { for: "form-type" }, t("review.which_form")), type);
  const usable = h("input", { type: "radio", name: "usable", value: "yes", checked: true });
  const notUsable = h("input", { type: "radio", name: "usable", value: "no" });
  const warning = message(t("review.will_leave"));
  const reason = h("textarea", { id: "reason", rows: "4", minlength: "10", maxlength: "500" });
  const why = h("div", { class: "field" }, h("label", { for: "reason" }, t("review.why")), reason, h("p", { class: "soft small" }, t("review.why_hint")));
  // A number needs no reason. Moving a form or leaving it out does, because that changes which votes count.
  const swap = () => {
    numbers[whole ? "hidden" : "disabled"] = notUsable.checked;
    warning.hidden = !notUsable.checked;
    reason.required = notUsable.checked || r.kind === "station";
    why.hidden = !reason.required;
  };
  usable.addEventListener("change", swap);
  notUsable.addEventListener("change", swap);
  swap();
  const result = h("div", { "aria-live": "polite" });
  const send = h("button", { class: "main big" }, t("review.save"));
  const form = h("form", {}, !whole && numbers, others,
    h("h2", {}, t("review.decision")),
    h("fieldset", {}, h("legend", { class: "hide-text" }, t("review.usable")),
      h("label", { class: "choice" }, usable, t("review.yes")), h("label", { class: "choice" }, notUsable, t("review.no"))),
    whole && numbers, typeField, warning,
    why, result, h("div", { class: "actions" }, send));
  let lacking;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    lacking?.remove();
    const empty = rows.find((x) => x.mark.value === "written" && !x.input.value.trim());
    if (!notUsable.checked && empty) {
      empty.input.after(lacking = message(t("review.fill", { name: empty.label }), "bad"));
      return empty.input.focus();
    }
    const typed = (x) => ({ mark: x.mark.value, as_written: x.input.value.trim() });
    const body = notUsable.checked ? { not_usable: true }
      : whole ? { fields: Object.fromEntries(rows.map((x) => [x.field, typed(x)])) } : typed(rows[0]);
    send.disabled = true;
    try {
      const saved = await api(`${path}/decision`, { method: "POST", body: { ...body, ...(type.value && !notUsable.checked && { form_type: type.value }), reason: reason.required ? reason.value.trim() : "" } });
      const note = t(saved.settled ? "review.saved" : "review.saved_more");
      await load(box, () => next(note));
    } catch (error) {
      send.disabled = false;
      if (error.code === "form_type_needed") typeField.hidden = false; // the station has a form for each seat
      show(result, saveError(error, form));
    }
  });
  return form;
}

load(box, () => asStaff(box, t("staff.review"), () => next()));
