// Admin: the elections being set up, the steps before one opens, and what can be done with an open one.
import { api, h, load, message, num, params, query, sentence, show, t, when } from "./common.js";
import { nav } from "./admin-nav.js";
import { changeScreen } from "./admin-change.js";
import { orderScreen } from "./admin-order.js";
import { askReason } from "./staff.js";

export const at = (values = {}) => `/admin?${query({ page: "elections", ...values })}`;
const path = (id, rest) => `/admin/elections/${encodeURIComponent(id)}/${rest}`;
const back = (href, text) => h("p", {}, h("a", { class: "tap", href }, text));

/** Which screen the address asks for: all elections, one being set up, one of its steps, or one change. */
export async function electionsPage(box, note) {
  const { election, step, change } = Object.fromEntries(params());
  const again = (text) => load(box, () => electionsPage(box, text));
  const said = note && message(note);
  if (change) return show(box, back(at(), t("admin.all_elections")), said, await changeScreen(change, again));
  if (election && step === "order") return show(box, back(at({ election }), t("admin.back_steps")), said, await orderScreen(election));
  if (election && step === "areas") return show(box, back(at({ election }), t("admin.back_steps")), said, await areasScreen(election, again));
  if (election) return show(box, back(at(), t("admin.all_elections")), said, await stepsScreen(election, again));
  return show(box, h("h1", {}, t("admin.page_elections")), nav(), said, await allElections(again));
}

async function allElections(again) {
  const o = await api("/admin/overview"), open = o.open_elections;
  const part = (title, ...content) => h("section", {}, h("h2", {}, t(title)), content);
  return [
    o.waiting_changes.length > 0 && part("admin.changes", h("ul", { class: "rows" }, o.waiting_changes.map((c) => h("li", { class: "switch" },
      h("p", {}, h("b", {}, t("admin.rows", { n: c.rows, kind: kindName(c.kind), election: c.election_id })), h("br"),
        h("span", { class: "soft" }, t("admin.sent_by", { who: c.sent_by, time: when(c.created_at) }))),
      h("a", { class: "button", href: at({ change: c.id }) }, t("admin.look")))))),
    part("admin.open", o.drafts.length ? h("ul", { class: "rows" }, o.drafts.map((e) => h("li", { class: "switch" },
      h("p", {}, h("b", {}, e.name), h("br"), h("span", { class: "soft" }, e.problem_count ? t("admin.to_fix", { n: e.problem_count }) : t("admin.ready"))),
      h("a", { class: "button", href: at({ election: e.id }) }, t("admin.set_up"))))) : h("p", {}, t("admin.no_drafts"))),
    open.some((e) => e.closed_seats) && part("admin.closed_seats", h("ul", { class: "rows" }, open.filter((e) => e.closed_seats).map((e) => h("li", { class: "switch" },
      h("p", {}, h("b", {}, e.name), h("br"), h("span", { class: "soft" }, t("admin.seats_left", { n: e.closed_seats }))),
      h("a", { class: "button", href: at({ election: e.id, step: "order" }) }, t("admin.look")))))),
    open.length > 0 && part("admin.open_now", h("ul", { class: "rows" }, open.map((e) => h("li", { class: "switch" },
      h("p", {}, h("b", {}, e.name), h("br"), h("span", { class: "soft" }, t("admin.ask_people_about"))),
      h("button", { type: "button", onclick: () => askPeople(e, again) }, t("admin.ask_people")))))),
  ];
}
export const kindName = (kind) => sentence(kind.replaceAll("-", " "));

/** The API sends at most 500 forms at a time, so it is asked again until none are left. */
const askPeople = (e, again) => askReason(t("admin.ask_people_title"), t("admin.ask_people_sure", { name: e.name }), t("admin.ask_people"), async (reason) => {
  let sent = 0;
  for (let more = 1; more > 0; sent += more) more = (await api(path(e.id, "ask-people"), { method: "POST", body: { reason } })).sent;
  await again(t("admin.asked_people", { n: sent }));
});

// Setting up one election ---------------------------------------------------------------------------------------

const STEPS = ["wrong_number_of_areas", "ballot_order_not_confirmed"]; // these have their own screen
async function stepsScreen(id, again) {
  const setup = await api(path(id, "setup"));
  const { election, loaded, problems } = setup;
  if (election.status !== "draft") return [h("h1", {}, election.name), h("p", { class: "lead" }, t("admin.already_open"))];
  const rest = problems.filter((p) => !STEPS.includes(p.code));
  const areas = problems.some((p) => p.code === "wrong_number_of_areas");
  const seats = setup.seats_not_confirmed.length;
  const step = (name, about, done, link) => h("li", { class: "switch" },
    h("p", {}, h("b", {}, t(name)), h("br"), h("span", { class: "soft" }, about)),
    link ? h("a", { class: done ? "button" : "button main", href: link }, t(done ? "admin.look" : "admin.do_this")) : null);
  const others = setup.problem_count - seats, ready = others === 0 && seats < loaded.seats;
  const sure = seats ? `${t("admin.open_closed", { n: seats })} ${t("admin.open_sure")}` : t("admin.open_sure");
  const go = () => askReason(t("admin.open_title", { name: election.name }), sure, t("admin.open_go"), async (reason) => {
    await api(path(id, "open"), { method: "POST", body: { reason, closed_seats: seats } });
    await again(t("admin.opened"));
  });
  return [h("h1", {}, election.name),
    h("p", { class: "soft" }, t("admin.loaded", { stations: loaded.polling_stations, seats: loaded.seats, candidates: loaded.candidates })),
    h("ol", { class: "rows" },
      step("admin.step_areas", areas ? t("admin.areas_differ") : t("admin.areas_match"), !areas, at({ election: id, step: "areas" })),
      loaded.seats > 0 && step("admin.step_order", seats ? t("admin.seats_left", { n: seats }) : t("admin.seats_done"), !seats, at({ election: id, step: "order" })),
      step("admin.step_rest", rest.length ? t("admin.rest_left") : t("admin.rest_done"), !rest.length)),
    rest.length > 0 && h("ul", { class: "problems" }, rest.map((p) => h("li", {}, `${t(`setup.${p.code}`)}: ${p.what}`))),
    setup.problem_count > problems.length && h("p", { class: "soft" }, t("admin.first_problems", { n: problems.length })),
    ready && seats > 0 && h("p", {}, t("admin.open_closed", { n: seats })),
    ready ? h("button", { type: "button", class: "main big", onclick: go }, t("admin.open_button")) : h("p", { class: "soft" }, t("admin.open_later"))];
}

async function areasScreen(id, again) {
  const { expected_areas: expected, loaded } = await api(path(id, "setup"));
  const inputs = Object.fromEntries(Object.keys(expected).map((kind) => [kind,
    h("input", { id: `a-${kind}`, type: "number", min: 0, max: 10000, required: true, inputmode: "numeric", value: expected[kind] })]));
  const form = h("form", {}, h("div", { class: "fields" }, Object.entries(inputs).map(([kind, input]) => h("div", { class: "field" },
    h("label", { for: `a-${kind}` }, t(`admin.areas_${kind}`)), input,
    h("p", { class: loaded[kind] === expected[kind] ? "soft" : "differs" }, t("admin.areas_loaded", { n: num(loaded[kind]) }))))),
    h("button", { class: "main" }, t("admin.save")));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const areas = Object.fromEntries(Object.entries(inputs).map(([kind, input]) => [kind, Number(input.value)]));
    askReason(t("admin.step_areas"), Object.entries(areas).map(([kind, n]) => `${t(`admin.areas_${kind}`)}: ${num(n)}.`).join(" "), t("admin.save"),
      async (reason) => { await api(path(id, "expected-areas"), { method: "POST", body: { areas, reason } }); await again(t("admin.limits_done")); });
  });
  return [h("h1", {}, t("admin.step_areas")), h("p", {}, t("admin.areas_about")), form];
}
