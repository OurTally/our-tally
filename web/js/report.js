// "Report a mistake" on a form: one button, then what is wrong.
import { $, api, h, lastPart, message, newKey, show, t, when } from "./common.js";

/** People do not use station codes, so none is shown, even where a reviewer typed one in a reason. */
export const withoutCodes = (text) => String(text ?? "").replace(/\b\d{15}\b/g, "…");

const WRONG = ["wrong_number", "wrong_station", "wrong_form", "bad_photo", "other"];

/** `rows` are the numbers a person can point at; without them only the whole form can be marked. */
export const wrongButton = (version, rows = []) =>
  h("button", { type: "button", onclick: () => ask(version, rows) }, t("report.button"));

function ask(version, rows) {
  const key = newKey();
  const note = h("textarea", { id: "r-note", rows: "2", maxlength: "500", "aria-describedby": "r-private" });
  const result = h("div", { "aria-live": "polite" });
  const send = h("button", { class: "main" }, t("button.send"));
  const entry = h("form", {},
    whatIsWrong(rows),
    h("div", { class: "field" },
      h("label", { for: "r-note" }, t("report.note")), note,
      h("p", { id: "r-private", class: "soft small" }, t("report.private"))),
    result,
    h("div", { class: "actions" }, send, h("button", { type: "button", onclick: () => dialog.close() }, t("button.cancel"))));
  const dialog = h("dialog", { "aria-labelledby": "r-title" }, h("h2", { id: "r-title" }, t("report.title")), entry);
  entry.addEventListener("submit", async (event) => {
    event.preventDefault();
    const chosen = new FormData(entry);
    const body = { problem: chosen.get("problem") };
    if (body.problem === "wrong_number") body.field = chosen.get("field");
    if (body.field === "") {
      show(result, message(t("report.which"), "bad"));
      return entry.elements.field.focus();
    }
    if (!body.problem) return show(result, message(t("report.choose"), "bad"));
    if (note.value.trim()) body.note = note.value.trim();
    send.disabled = true;
    try {
      await api("/reports", { method: "POST", key, body: { version_id: version, ...body } });
      const form = `/forms/${encodeURIComponent($("#form")?.dataset.id ?? lastPart())}`; // the browser keeps a form for a short time, so get it again first
      await fetch(form, { cache: "reload", signal: AbortSignal.timeout(5000) }).then((reply) => reply.text()).catch(() => {});
      const close = h("button", { type: "button", class: "main", onclick: () => dialog.close() }, t("button.close"));
      dialog.querySelector("h2").remove();
      dialog.setAttribute("aria-label", t("report.button"));
      show(entry, message(t("report.thanks")), h("div", { class: "actions" }, close));
      close.focus();
    } catch (error) {
      send.disabled = false;
      show(result, message(error.status === 409 ? t("report.changed") : error.message, "bad"));
    }
  });
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}

function whatIsWrong(rows) {
  const number = h("select", { name: "field", hidden: true, "aria-label": t("report.which") },
    h("option", { value: "" }, t("report.which")), rows.map((r) => h("option", { value: r.field }, r.label)));
  const choices = h("fieldset", { "aria-labelledby": "r-title" }, WRONG.filter((name) => rows.length || name !== "wrong_number").map((name) =>
    [h("label", { class: "choice" }, h("input", { type: "radio", name: "problem", value: name }), t(`report.${name}`)), name === "wrong_number" && number]));
  choices.addEventListener("change", () => { number.hidden = !choices.querySelector("[value=wrong_number]")?.checked; });
  return choices;
}

/** What people marked as wrong on this form, and what came of it. */
export function marksList(marks, label) {
  if (!marks?.length) return null;
  return h("section", {}, h("h2", {}, t("marks.title")), h("ul", { class: "marks" }, marks.map((m) => {
    const number = m.problem === "wrong_number";
    return h("li", {},
      h("p", {}, t("marks.who", { n: m.count, thing: number ? label(m.field) : t(`report.${m.problem}`) })),
      h("p", { class: "result" }, t(`marks.${m.outcome}${m.outcome === "confirmed" && number ? "_number" : ""}`)),
      m.reason && h("p", {}, t("form.reason", { reason: withoutCodes(m.reason) })),
      m.decided_at && h("p", { class: "soft small" }, t("marks.decided", { time: when(m.decided_at) })));
  })));
}
