// Staff: the names on the volunteer leaderboard, the most reported first.
import { $, api, h, load, message, show, t, when } from "./common.js";
import { askReason, asStaff } from "./staff.js";

const box = $("#names");
const REASONS = ["abusive", "real_person", "campaigning", "advert", "other"];
const again = (note) => load(box, () => draw(note));

function strike(x) {
  const reason = h("select", { id: "strike-why", required: true }, h("option", { value: "" }, t("review.choose")), REASONS.map((r) => h("option", { value: r }, t(`names.${r}`))));
  const reset = h("input", { type: "checkbox" }), result = h("div", { "aria-live": "polite" }), go = h("button", { class: "main" }, t("names.strike"));
  const form = h("form", {}, h("div", { class: "field" }, h("label", { for: "strike-why" }, t("names.why")), reason),
    h("label", { class: "choice" }, reset, t("names.reset")), result,
    h("div", { class: "actions" }, go, h("button", { type: "button", onclick: () => dialog.close() }, t("button.cancel"))));
  const dialog = h("dialog", { "aria-labelledby": "strike-title" }, h("h2", { id: "strike-title" }, t("names.strike_title", { name: x.name })), form);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    go.disabled = true;
    try {
      await api(`/moderation/names/${encodeURIComponent(x.id)}/strike`, { method: "POST", body: { reason: reason.value, reset: reset.checked } });
      dialog.close();
      await again(t("names.done", { name: x.name }));
    } catch (error) {
      go.disabled = false;
      show(result, message(error.message, "bad"));
    }
  });
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}

const undo = (x) => askReason(t("names.undo"), t("names.undo_about"), t("names.undo"), async (reason) => {
  await api(`/moderation/names/${encodeURIComponent(x.id)}/undo`, { method: "POST", body: { reason } });
  await again(t("names.undid", { name: x.name }));
});

async function draw(note) {
  const { names, struck, next_cursor: start } = await api("/moderation/names");
  const item = (x) => h("li", { class: "switch" }, h("p", {}, h("b", {}, x.name), x.reports > 0 && ` · ${t("names.reports", { n: x.reports })}`),
    h("button", { type: "button", onclick: () => strike(x) }, t("names.strike")));
  const rows = h("ul", { class: "rows" }, names.map(item)), more = h("button", { type: "button", hidden: !start }, t("button.more"));
  let cursor = start;
  more.addEventListener("click", async () => {
    more.disabled = true;
    try {
      const page = await api(`/moderation/names?cursor=${encodeURIComponent(cursor)}`);
      rows.append(...page.names.map(item));
      cursor = page.next_cursor;
      more.hidden = !cursor;
    } catch (error) { more.textContent = t("button.failed", { error: error.message }); }
    more.disabled = false;
  });
  show(box, h("h1", {}, t("names.title")), note && message(note), names.length ? [rows, more] : h("p", {}, t("names.none")),
    struck.length > 0 && h("details", {}, h("summary", {}, t("names.struck")), h("ul", { class: "rows" }, struck.map((x) => h("li", { class: "switch" },
      h("p", {}, h("b", {}, x.name), ` · ${t(`names.${x.reason}`)} · ${when(x.at)}`, x.reset && ` · ${t("names.was_reset")}`, x.undone_at && ` · ${t("names.undone", { time: when(x.undone_at) })}`),
      !x.undone_at && h("button", { type: "button", onclick: () => undo(x) }, t("names.undo")))))));
}
load(box, () => asStaff(box, t("names.title"), draw));
