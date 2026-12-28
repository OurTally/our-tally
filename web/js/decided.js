// Decisions that a reviewer already made, and correcting one. Shown on the review page.
import { api, h, load, message, moment, openPhoto, show, t, valueText } from "./common.js";
import { saveError } from "./staff.js";

const MARKS = ["written", "blank", "dash_only", "unreadable"];

export const decidedLink = (box, back) => h("p", {}, h("button", { type: "button", onclick: () => load(box, () => past(box, back)) }, t("decided.title")));

async function past(box, back, note) {
  const { items } = await api("/staff/decisions");
  show(box, note && message(note), h("p", {}, h("button", { type: "button", onclick: () => load(box, back) }, t("decided.back"))),
    h("h1", {}, t("decided.title")), h("p", { class: "lead" }, t(items.length ? "decided.about" : "decided.none")),
    h("ul", { class: "rows" }, items.map((d) => h("li", { class: "block" },
      h("p", {}, h("a", { href: `/form/${encodeURIComponent(d.form_id)}` }, t("decided.station", d.station)), h("br"),
        h("span", { class: "soft small" }, moment(d.decided_at), !d.mine && ` · ${t("decided.other")}`)),
      h("ul", { class: "rows" }, d.numbers.map((x) => h("li", { class: "switch" }, h("p", {}, `${x.label}: `, h("b", {}, valueText(x))),
        h("button", { type: "button", "aria-label": t("decided.change_name", { name: x.label }), onclick: () => correction(box, back, d, x) }, t("decided.change")))))))));
  scrollTo(0, 0);
}

function correction(box, back, d, x) {
  const url = `/reviews/${encodeURIComponent(d.id)}/form`;
  const input = h("input", { id: "right", inputmode: "numeric", autocomplete: "off", maxlength: "100" });
  const mark = h("select", { "aria-label": t("help.whole_box", { name: x.label }) }, MARKS.map((m) => h("option", { value: m }, t(`review.${m}`))));
  mark.addEventListener("change", () => { input.disabled = mark.value !== "written"; if (input.disabled) input.value = ""; });
  const reason = h("textarea", { id: "reason", rows: "3", required: true, minlength: "10", maxlength: "500" });
  const result = h("div", { "aria-live": "polite" });
  const send = h("button", { class: "main big" }, t("decided.save"));
  const list = (note) => load(box, () => past(box, back, note));
  const form = h("form", {}, h("fieldset", {}, h("div", { class: "entry" }, h("label", { for: "right" }, x.label), input, mark)),
    h("div", { class: "field" }, h("label", { for: "reason" }, t("review.why")), reason, h("p", { class: "soft small" }, t("review.why_hint"))),
    d.in_tally && h("p", {}, t("decided.in_tally")), result,
    h("div", { class: "actions" }, send, h("button", { type: "button", onclick: () => list() }, t("button.cancel"))));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (mark.value === "written" && !input.value.trim()) {
      show(result, message(t("review.fill", { name: x.label }), "bad"));
      return input.focus();
    }
    send.disabled = true;
    try {
      const saved = await api(`/reviews/${encodeURIComponent(d.id)}/correction`, { method: "POST",
        body: { field: x.field, mark: mark.value, as_written: input.value.trim(), reason: reason.value.trim() } });
      await list(t(saved.settled ? "decided.saved" : "review.saved_more"));
    } catch (error) {
      send.disabled = false;
      show(result, saveError(error, form));
    }
  });
  const photo = h("img", { src: url, alt: t("help.whole_photo") });
  photo.addEventListener("error", () => photo.replaceWith(message(t("review.photo_failed"), "bad")));
  show(box, h("h1", {}, t("decided.change_name", { name: x.label })), h("p", {}, t("decided.station", d.station), h("br"), t("decided.before"), " ", h("b", {}, valueText(x))),
    h("div", { class: "work sides photo" }, h("div", { class: "beside" }, h("button", { type: "button", class: "sheet-photo", onclick: () => openPhoto(url, t("help.whole_photo")) }, photo)), form));
  scrollTo(0, 0);
}
