// Who leads in every race of one office: the colours of the map, its key, and in how many races each party leads.
import { api, h, num, query, t } from "./common.js";
import { symbol } from "./symbol.js";

const LEVELS = ["county", "constituency", "ward"];
const VOTED = { president: 0, mp: 2, mca: 3 }; // where the seat is voted for. The others: a county
// Independent candidates have no party colour. Where two of them lead in parts of one race, each needs its own.
const GREYS = ["#8c8c8c", "#c4c4c4", "#5c5c5c", "#a8a8a8"];
const FEW = 8;

/** The races inside the last area of `path`, or where one race covers more than that, the areas inside it. A ward shows those beside it. */
export async function racesIn(election, office, path, v) {
  const inside = path.slice(0, 2), voted = VOTED[office] ?? 1;
  const found = await api(`/elections/${encodeURIComponent(election.id)}/leaders?${query({ office, area: inside.at(-1)?.id, v })}`);
  return { ...found, one: voted <= inside.length, level: LEVELS[Math.max(inside.length + 1, voted) - 1] };
}

export const partyName = (p) => p.name ?? t(p.key === "independent" ? "party.independent" : "party.none");
/** "United Democratic Alliance (UDA)". */
export const fullName = (p) => (p.short && p.short !== p.name ? `${p.name} (${p.short})` : partyName(p));
const partyShort = (p) => p.short ?? partyName(p);

/** Everyone who leads somewhere, most places first, each with a colour. In one race they are people, in many they are parties. */
export function keyOf({ places, one }) {
  const found = new Map();
  for (const { leader } of places) {
    if (!leader) continue;
    const id = one ? leader.name : leader.party.key;
    found.set(id, { ...(found.get(id) ?? { id, leader, n: 0 }), n: (found.get(id)?.n ?? 0) + 1 });
  }
  const used = new Set();
  return [...found.values()].sort((a, b) => b.n - a.n || (a.id < b.id ? -1 : 1)).map((x) => {
    const own = x.leader.party.colour;
    const colour = own && !used.has(own) ? own : GREYS.find((c) => !used.has(c)) ?? GREYS[0];
    if (one) used.add(colour); // many races: all independent candidates share one line, and one grey
    return { ...x, colour };
  });
}

const swatch = (colour) => { const i = h("i", { class: "swatch" }); if (colour) i.style.setProperty("--c", colour); return i; };

/** The words beside the colours on the map. */
export function keyList(races) {
  const all = keyOf(races), { places, one } = races;
  const name = (x) => (one ? [x.leader.called, " ", h("span", { class: "soft" }, partyShort(x.leader.party))] : partyShort(x.leader.party));
  return h("ul", { class: "map-key" }, all.slice(0, FEW).map((x) => h("li", {}, swatch(x.colour), h("span", {}, name(x)))),
    all.length > FEW && h("li", {}, t("map.others", { n: all.length - FEW })),
    places.some((p) => p.tie) && h("li", {}, h("i", { class: "swatch tied" }), t("map.tie")),
    places.some((p) => !p.leader && !p.tie) && h("li", {}, swatch(), t("map.no_votes")));
}

/** "Wajir North: Daud Ibrahim (UDP) leads by 120 votes. 3 of 60 forms tallied" */
export function placeWords(p) {
  const far = t("progress.some", { tallied: p.tallied, n: p.forms_total });
  if (p.tie) return `${p.name}: ${t("map.tie")}. ${far}`;
  if (!p.leader) return `${p.name}: ${far}`;
  const { name, party, votes, ahead_by: n } = p.leader, who = `${name} (${partyShort(party)})`;
  return `${p.name}: ${n === null ? t("lead.only", { name: who, votes: t("lead.votes", { n: votes, text: num(votes) }) }) : t("lead.leads", { name: who, gap: t("lead.votes", { n, text: num(n) }) })}. ${far}`;
}

/** In how many races each party leads and is behind. Before there are votes, how many candidates it has. */
export function partyTable({ parties, places }, whole, election) {
  if (!parties.length) return [];
  const voted = places.filter((p) => p.leader || p.tie).length, shown = whole.on ? parties : parties.slice(0, FEW);
  const row = (p) => h("tr", {}, h("th", { scope: "row" }, h("span", { class: "party" }, swatch(p.colour ?? GREYS[0]), symbol(p.symbol),
    h("span", {}, election.slug.startsWith("by-") ? fullName(p) : h("a", { href: `/${election.slug}/parties/${p.slug}` }, fullName(p)), p.tied > 0 && h("span", { class: "soft" }, t("party.tied", { n: p.tied }))))), voted ? [h("td", {}, h("b", {}, num(p.led))), h("td", {}, num(p.behind))] : h("td", {}, h("b", {}, num(p.candidates))));
  return [h("div", { class: "heading" }, h("h2", {}, t("party.title"))),
    voted > 0 && h("p", { class: "soft" }, t("party.voted", { n: voted, all: places.length })),
    h("table", { class: "parties" }, h("thead", {}, h("tr", {}, (voted ? ["party.party", "party.led", "party.behind"] : ["party.party", "party.candidates"]).map((k) => h("th", { scope: "col" }, t(k))))), h("tbody", {}, shown.map(row))),
    shown.length < parties.length && h("button", { type: "button", class: "full", onclick: whole.open }, t("party.all", { n: parties.length }))];
}
