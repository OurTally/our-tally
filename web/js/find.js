// Finding a polling station: by its name in every open election, or by choosing a county, a constituency and a ward of one.
import { $, api, bar, h, list, load, message, officeName, params, query, show, t } from "./common.js";
import { rowsBefore, samePlace } from "./back.js";
import { placesList } from "./places.js";
import { which } from "./which.js";

const NEXT = ["county", "constituency", "ward"];
const typed = $("#q"), found = $("#found"), count = $("#count"), choose = $("#choose");
let election, office, open, wait;
let turn = 0; // a slow reply for older letters must not replace a newer one

const address = (path) => `/find?${query({ election: election.slug, office, at: path.map((a) => a.id).join(".") })}`;

async function start() {
  const chosen = await which();
  if (!chosen?.office) return show(choose, message(t(chosen ? "home.no_seats" : "home.no_election")));
  ({ election, office } = chosen);
  open = chosen.elections.filter((e) => e.status === "open");
  if (!open.length || ([election.slug, election.id].includes(params().get("election")) && !open.includes(election))) open = [election]; // the address asks for one that is over
  const looking = typed.value && look(rowsBefore > 8 * open.length ? rowsBefore : 8);
  await areas();
  await looking;
  samePlace();
}

/** Where there is only one area to choose, as in a by-election, it is chosen. */
async function areas() {
  const wanted = (params().get("at") ?? "").split(".").filter(Boolean), path = [];
  let next = [];
  while (path.length < 3) {
    next = list(await api(`/elections/${encodeURIComponent(election.id)}/areas?${query({ parent: path.at(-1)?.id, office })}`)).filter((a) => a.forms_total > 0);
    const only = next.length === 1, area = only ? next[0] : next.find((a) => String(a.id) === wanted[path.length]);
    if (!area) break;
    path.push({ ...area, only });
  }
  const back = path.map((a, i) => !a.only && h("li", {}, h("a", { class: "tap", href: address(path.slice(0, i)) }, t(`find.other_${NEXT[i]}`)))).filter(Boolean);
  const last = path.at(-1), others = [back.length > 0 && h("ul", { class: "back" }, back.at(-1)), // one step back; the rest are a tap further
    h("p", { class: "others" }, `${election.name}, ${officeName(office)}`, open.some((e) => e !== election) && `. ${t("home.others")}`, open.map((e) => e !== election && [" ", h("a", { href: `/find?${query({ election: e.slug })}` }, e.name)]))];
  if (path.length < 3) {
    return show(choose, h("h2", {}, last ? t(`home.in_${last.kind}`, { name: last.name }) : t("home.choose_county")), others,
      h("ul", { class: "rows areas", "aria-label": t("progress.list") }, next.map((a) => h("li", {}, h("a", { href: address([...path, a]) }, h("b", {}, a.name),
        bar(a.tallied, a.waiting + a.missing), h("span", {}, t("progress.short", { tallied: a.tallied, n: a.forms_total })))))));
  }
  const rows = await placesList({ election: election.id, area: last.id, office, limit: !typed.value && rowsBefore });
  show(choose, h("h2", {}, t("home.votes_where", { name: last.name })), others, rows && h("div", {}, rows.nodes));
}

async function look(limit = 8) {
  const mine = ++turn, q = typed.value.trim(), now = params();
  if (q) now.set("q", q); else now.delete("q");
  history.replaceState(null, "", `/find?${now}`); // so Back comes to the same list
  if (!office) return; // start() looks once it has loaded
  choose.hidden = q.length > 1;
  if (q.length < 2) { count.textContent = ""; return show(found); }
  try {
    const lists = (await Promise.all(open.map((e) => placesList({ election: e.id, office: e === election && office, q, limit }, (open.length > 1 || e !== election) && e.name)))).filter(Boolean);
    if (mine !== turn) return;
    count.textContent = lists.length ? t("find.count", { n: lists.reduce((n, x) => n + x.found, 0) }) : "";
    show(found, lists.length ? lists.map((x) => h("div", {}, x.nodes)) : message(t("find.none")));
    choose.hidden = lists.length > 0; // nothing with that name: choose a county instead
  } catch (error) {
    if (mine === turn) show(found, message(error.message, "bad"), h("button", { type: "button", onclick: () => look(limit) }, t("button.again")));
  }
}

// The box works from the start: on slow data people type before the lists arrive.
typed.value = typed.value || (params().get("q") ?? "");
typed.addEventListener("input", () => { clearTimeout(wait); wait = setTimeout(look, 250); });
$("#search").addEventListener("submit", (event) => { event.preventDefault(); clearTimeout(wait); look(); });
load(choose, start);
