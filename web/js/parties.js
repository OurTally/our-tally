// How the parties do in a whole general election: all of them seat by seat, or one party with its regions and counties.
import { $, api, day, h, lastPart, load, named, num, openElections, resultsPage, show, t, titled } from "./common.js";
import { share } from "./lead.js";
import { change, inPlace, keepUp, quiet } from "./live.js";
import { fullName, partyName } from "./races.js";
import { symbol } from "./symbol.js";
import { addText } from "./text.js";
import PARTIES from "../text/en/parties.js";

addText(PARTIES);

const box = $("#parties"), one = named().length > 2 && lastPart();
let election, found, office, open = new Set();

const page = (slug) => `/${election.slug}/parties${slug ? `/${slug}` : ""}`;
const seatName = (o) => t(`party.seat.${o}`);
/** Before there are votes in any race for an office, its candidates are all there is to say. */
const voted = (o) => found.offices.find((x) => x.office === o).voted > 0;
const anyVotes = () => found.offices.some((o) => o.office !== "president" && o.voted > 0);

function trail(...steps) {
  return h("nav", { class: "trail", "aria-label": t("home.where") }, h("ol", {}, steps.map(([name, href]) =>
    h("li", {}, href ? h("a", { href }, name) : h("b", { "aria-current": "page" }, name)))));
}

function everyParty() {
  const seats = found.offices.filter((o) => o.office !== "president"), what = anyVotes() ? "led" : "candidates";
  const cell = (p, o) => { const n = p.seats[o.office]?.[what] ?? 0; return h("td", { "data-seat": seatName(o.office) }, n ? h("b", {}, num(n)) : what === "led" && !o.voted ? "–" : "0"); };
  return [trail([election.name, `/${election.slug}`], [t("party.title")]), h("h1", {}, t("party.title")),
    h("p", {}, t(`party.shows_${what}`)),
    what === "led" && h("p", { class: "soft" }, t("party.voted", { n: seats.reduce((sum, o) => sum + o.voted, 0), all: seats.reduce((sum, o) => sum + o.races, 0) })),
    h("table", { class: "by-seat" }, h("thead", {}, h("tr", {}, h("th", { scope: "col" }, t("party.party")), seats.map((o) => h("th", { scope: "col" }, seatName(o.office))))),
      h("tbody", {}, found.parties.map((p) => h("tr", {}, h("th", { scope: "row" }, h("span", { class: "party" }, mark(p), symbol(p.symbol), h("a", { href: page(p.slug) }, fullName(p)))),
        seats.map((o) => cell(p, o))))))];
}

function mark(p) {
  const node = h("i", { class: "swatch" });
  node.style.setProperty("--c", p.colour ?? "#8c8c8c");
  return node;
}

/** Each seat: where the party leads and is behind, and its share of the votes tallied for that seat. */
function bySeat(p) {
  const some = found.offices.some((o) => o.voted > 0), rows = found.offices.filter((o) => p.seats[o.office]);
  return h("table", {}, h("thead", {}, h("tr", {}, ["party.seat", ...(some ? ["party.led", "party.behind", "home.share"] : ["party.candidates"])].map((k) => h("th", { scope: "col" }, t(k))))),
    h("tbody", {}, rows.map(({ office: o, voted: n, votes: all }) => {
      const x = p.seats[o];
      return h("tr", {}, h("th", { scope: "row" }, h("a", { href: resultsPage(election, o) }, seatName(o))),
        !some ? h("td", {}, h("b", {}, num(x.candidates)))
          : [h("td", {}, h("b", {}, n ? num(x.led) : "–")), h("td", {}, n ? num(x.behind) : "–"), h("td", {}, x.votes === null || !all ? "–" : share(x.votes, all))]);
    })));
}

/** The regions people know, each with its counties. */
function byRegion(p) {
  const seats = found.offices.filter((o) => p.seats[o.office]).map((o) => o.office);
  if (!seats.includes(office)) office = seats.includes("mp") ? "mp" : seats[0];
  const what = voted(office) ? "led" : "candidates", regions = new Map();
  for (const a of found.counties) if (a.races[office]) regions.set(a.region ?? a.name, [...(regions.get(a.region ?? a.name) ?? []), a]);
  const n = (a) => a.seats[office]?.[what] ?? 0;
  // The president is one race, so there a county counts as one place where the party leads or not.
  const words = (some) => { const sum = some.reduce((all, a) => all + n(a), 0);
    if (what === "candidates") return office === "president" ? "" : num(sum);
    return t("party.leads_of", { n: sum, all: some.reduce((all, a) => all + a.races[office], 0) }); };
  const line = (a) => h("li", {}, h("a", { href: `${resultsPage(election, office)}/${a.slug}` }, a.name, h("span", {}, words([a]))));
  return [h("h2", {}, t("party.regions")),
    h("div", { class: "orders where", role: "group", "aria-label": t("party.seat") }, seats.map((o) =>
      h("button", { type: "button", "aria-pressed": String(o === office), onclick: () => { office = o; draw(); } }, seatName(o)))),
    h("p", { class: "soft" }, t(what === "led" ? `party.leads_${office === "president" ? "counties" : "seats"}` : "party.shows_candidates")),
    h("ul", { class: "regions" }, [...regions].map(([name, some]) => h("li", {}, h("details", { open: open.has(name), ontoggle: (e) => { open[e.target.open ? "add" : "delete"](name); } },
      h("summary", {}, name, h("span", {}, words(some))), h("ul", {}, some.map(line))))))];
}

/** What the Registrar's register says, word for word. */
function about(p) {
  const f = found.facts;
  if (!f) return null;
  const line = (k, words, n) => words && h("div", {}, h("dt", {}, t(`party.about.${k}`, { n })), h("dd", {}, words));
  return [h("h2", {}, t("party.about")), h("p", {}, t(f.now ? "party.was" : "party.is", { name: fullName(p), now: f.now, day: day(f.registered) })),
    h("dl", { class: "about" }, ["symbol", "colours", "slogan", "office"].map((k) => line(k, f[k])), line("earlier", f.earlier.join(", "), f.earlier.length)),
    h("p", { class: "soft" }, h("a", { href: f.source.link }, t("party.source", { date: f.source.date })))];
}

function oneParty() {
  const p = found.party;
  titled(`${fullName(p)}, ${election.name}`);
  return [trail([election.name, `/${election.slug}`], [t("party.title"), page()], [p.short ?? partyName(p)]),
    h("h1", {}, symbol(p.symbol), fullName(p)), bySeat(p), about(p), byRegion(p)];
}

const draw = () => show(box, one ? oneParty() : everyParty());
const ask = () => api(`/elections/${encodeURIComponent(election.id)}/parties${one ? `/${encodeURIComponent(one)}` : ""}`);

load(box, async () => {
  election = (await openElections()).find((e) => e.slug === named()[0]);
  found = await ask();
  draw();
  const finished = () => election.status === "closed";
  keepUp(async () => {
    const newer = await ask();
    if (JSON.stringify(newer) !== JSON.stringify(found)) {
      await quiet();
      found = newer;
      inPlace(() => change(box, one ? oneParty() : everyParty()));
    }
    return { finished: finished() };
  }, { finished: finished() });
});
