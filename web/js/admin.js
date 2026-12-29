import ADMIN from "../text/en/admin.js";
import { electionsPage } from "./admin-elections.js";
import { here, nav } from "./admin-nav.js";
import { sourcesPart } from "./admin-sources.js";
import { $, api, h, load, message, num, sentence, show, t } from "./common.js";
import { sessionsPart, suspectsPart } from "./sessions.js";
import { askReason, asStaff, mySessionsPart } from "./staff.js";
import { store } from "./store.js";
import { addText } from "./text.js";

addText(ADMIN);

const box = $("#admin");
const SETTINGS = [["answers_needed.normal", 1, 9], ["answers_needed.close_or_disputed", 2, 9], ["max_answers", 2, 25], ["reviewers_needed.normal", 1, 5],
  ["reviewers_needed.close_or_disputed", 1, 5], ["new_helper_known_items", 1, 20], ["flags_needed", 2, 9]];
const sum = (rows, name) => rows.reduce((total, row) => total + row[name], 0);
const post = (path, body, method = "POST") => api(path, { method, body });
const figure = (name, value) => h("div", {}, h("dt", {}, t(`admin.${name}`)), h("dd", {}, value));

function age(iso) {
  if (!iso) return t("admin.none");
  const hours = (Date.now() - new Date(iso)) / 3600000;
  return hours < 1 ? t("admin.under_hour") : hours < 48 ? t("admin.hours", { n: Math.floor(hours) }) : t("admin.days", { n: Math.floor(hours / 24) });
}

async function draw(note) {
  if (here === "elections") return electionsPage(box, note);
  const [o, settings] = await Promise.all([api("/admin/overview"), api("/admin/settings")]);
  store.set("admin", true); // form pages then offer to tally a form again; the server still asks who it is
  const again = (text) => load(box, () => draw(text));
  const part = (title, ...content) => h("section", {}, h("h2", {}, t(title)), content);
  const pages = { now: () => h("div", { class: "sides" }, h("div", { class: "beside panel" },
    h("dl", { class: "figures" },
      figure("to_read", num(sum(o.queues, "jobs"))), figure("to_check", num(sum(o.tasks.filter((x) => x.state === "open"), "tasks"))),
      figure("marked", num(o.marks.checking + o.marks.with_reviewer)), figure("helping", num(o.helpers.active_now)),
      figure("spent_day", `$${o.spending.usd_last_24_hours.toFixed(2)}`)),
    h("details", {}, h("summary", {}, t("admin.more")), h("dl", { class: "figures" },
      figure("with_reviewer", num(o.marks.with_reviewer)), figure("oldest_mark", age(o.marks.oldest)), figure("trusted", num(o.helpers.trusted)),
      figure("suspended", num(o.helpers.suspended)), figure("known", num(o.known_items.open)),
      figure("spent", `$${o.spending.usd_total.toFixed(2)}`), figure("failed_calls", num(o.spending.failed_calls))))),
    h("div", {}, part("admin.work", workTable(o)),
    o.failed_jobs.length > 0 && part("admin.failed_jobs", o.failed_jobs.map((j) => h("div", { class: "block" },
      h("p", {}, h("b", {}, sentence(j.queue)), ` ${j.failed_reason ?? t("admin.no_reason")}`), h("p", { class: "code" }, j.version_id),
      h("button", { type: "button", onclick: () => askReason(t("admin.read_again"), t("admin.read_again_about"), t("button.again"),
        async (reason) => { await post(`/admin/jobs/${encodeURIComponent(j.id)}/retry`, { reason }); await again(t("admin.read_again_done")); }) }, t("button.again"))))),
    sourcesPart(o.source_questions),
    mySessionsPart()),
  ), people: () => [suspectsPart(), sessionsPart()], settings: () => [
    part("admin.limits", settingsForm(settings, again)),
    part("admin.switches", switches(settings, o.service_accounts, again)),
    part("admin.secrets", o.service_accounts.map((a) => h("p", {}, h("button", { type: "button", onclick: () =>
      askReason(t("admin.new_secret", { name: a.name }), t("admin.new_secret_about"), t("admin.make"), async (reason) => {
        const made = await post(`/admin/service-accounts/${encodeURIComponent(a.id)}`, { new_secret: true, reason }, "PATCH");
        await again(t("admin.secret_once", { id: a.id, secret: made.client_secret }));
        scrollTo(0, 0); // the message with the secret stands at the top
      }) }, t("admin.new_secret", { name: a.name }))))),
  ] };
  show(box, h("h1", {}, t(here === "now" ? "admin.title" : `admin.page_${here}`)),
    nav(),
    note && message(note), pages[here]());
}

function workTable(o) {
  const rows = [
    ...o.queues.map((q) => [t(q.status === "doing" ? "admin.queue_doing" : "admin.queue_waiting", { name: sentence(q.queue) }), q.jobs, ""]),
    ...o.tasks.map((x) => [t("admin.task", { kind: t(`kind.${x.kind}`), reason: t(`why.${x.reason}`), who: t(x.state === "reviewer" ? "admin.for_reviewer" : "admin.for_helpers") }), x.tasks, age(x.oldest)])];
  if (!rows.length) return h("p", {}, t("admin.nothing"));
  return h("div", { class: "table", tabindex: "0", role: "region", "aria-label": t("admin.work") }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", { scope: "col" }, t("admin.work_name")), h("th", { scope: "col", class: "n" }, t("admin.how_many")), h("th", { scope: "col", class: "n" }, t("admin.oldest")))),
    h("tbody", {}, rows.map(([name, n, oldest]) => h("tr", {}, h("td", {}, name), h("td", { class: "n" }, num(n)), h("td", { class: "n" }, oldest))))));
}

const read = (settings, name) => name.split(".").reduce((v, k) => v?.[k], settings);
function settingsForm(settings, again) {
  const inputs = SETTINGS.map(([name, min, max]) => ({ name, label: t(`setting.${name}`), input: h("input", { id: `s-${name}`, type: "number", min, max, required: true, value: read(settings, name) }) }));
  const result = h("div", { "aria-live": "polite" });
  const form = h("form", {},
    h("div", { class: "fields" }, inputs.map((i) => h("div", { class: "field" }, h("label", { for: `s-${i.name}` }, i.label), i.input))),
    h("p", { class: "soft small" }, t("admin.limits_about")),
    result, h("button", { class: "main" }, t("admin.save")));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const changed = inputs.filter((i) => Number(i.input.value) !== read(settings, i.name));
    if (!changed.length) return show(result, message(t("admin.unchanged")));
    const body = {};
    for (const { name, input } of changed) {
      const [key, inner] = name.split(".");
      if (inner) body[key] = { ...body[key], [inner]: Number(input.value) }; else body[key] = Number(input.value);
    }
    askReason(t("admin.limits"), changed.map((i) => t("admin.from_to", { name: i.label, from: read(settings, i.name), to: i.input.value })).join(" "), t("admin.save"),
      async (reason) => { await post("/admin/settings", { ...body, reason }, "PATCH"); await again(t("admin.limits_done")); });
  });
  return form;
}

function switches(settings, accounts, again) {
  const all = [
    [t("admin.ai"), t("admin.ai_about"), settings.model_calls_on, (on, reason) => post("/admin/model-calls", { on, reason })],
    [t("admin.invitations"), t("admin.invitations_about"), settings.invitations_on, (on, reason) => post("/admin/invitations", { on, reason })],
    [t("admin.uploads"), t("admin.uploads_about"), settings.uploads_on, (on, reason) => post("/admin/settings", { uploads_on: on, reason }, "PATCH")],
    [t("admin.maintenance"), t("admin.maintenance_about"), settings.maintenance_on, (on, reason) => post("/admin/settings", { maintenance_on: on, reason }, "PATCH")],
    ...accounts.map((a) => [a.name, t("admin.account_about"), a.active, (on, reason) => post(`/admin/service-accounts/${encodeURIComponent(a.id)}`, { active: on, reason }, "PATCH")]),
  ];
  return h("ul", { class: "rows" }, all.map(([name, what, on, change]) => h("li", { class: "switch" },
    h("p", {}, h("b", {}, t(on ? "admin.on" : "admin.off", { name })), h("br"), h("span", { class: "soft small" }, what)),
    h("button", { type: "button", onclick: () => askReason(t(on ? "admin.switch_off_title" : "admin.switch_on_title", { name }), what, t(on ? "admin.switch_off" : "admin.switch_on"),
      async (reason) => { await change(!on, reason); await again(t(on ? "admin.off" : "admin.on", { name })); }) }, t(on ? "admin.switch_off" : "admin.switch_on")))));
}

load(box, () => asStaff(box, t("staff.admin"), () => draw()));
