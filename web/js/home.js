// One page for every level: Kenya, a county, a constituency or a ward. It opens where the seat is voted for.
import { $, api, ApiError, bar, clockGap, h, list, load, message, named, officeName, query, resultsPage, show, t } from "./common.js";
import { areaTurnout, candidates, lead, progress, ranked } from "./lead.js";
import { partyTable, racesIn } from "./races.js";
import { store } from "./store.js";
import { rowsBefore, samePlace } from "./back.js";
import { change, inPlace, keepUp, quiet } from "./live.js";
import { which } from "./which.js";

const LEVEL = { president: 0, governor: 1, senator: 1, woman_representative: 1, mp: 2, mca: 3 };
const NEXT = ["county", "constituency", "ward"];
const top = $("#area"), inside = $("#places");
let election, office;

const address = (path, forOffice = office) => resultsPage(election, forOffice, path);
const seats = (values) => api(`/elections/${encodeURIComponent(election.id)}/seats?${query(values)}`);

const inArea = async (parent, v) => list(await api(`/elections/${encodeURIComponent(election.id)}/areas?${query({ parent, office, v })}`, { newest: !v }));

async function start() {
  const chosen = await which();
  if (!chosen) return show(top, h("div", { class: "wrap" }, message(t("home.no_election"))));
  ({ election, office } = chosen);
  if (!office) return show(top, h("div", { class: "wrap" }, h("h1", {}, election.name), message(t("home.no_seats"))));
  await draw(chosen.offices);
}

/** The address only says which areas; the names come from the API, so no link can show a wrong one. Where there is one
    area to choose, as in a by-election, it is chosen. `next` are the areas inside the last one, `beside` the last one and those next to it. */
async function areas() {
  const wanted = named().slice(2), path = [];
  let beside = [];
  for (;;) {
    if (path.length === 3) return { path, next: [], beside };
    const all = await inArea(path.at(-1)?.id);
    const slug = wanted[path.length], next = all.filter((a) => a.forms_total > 0), only = next.length === 1 && path.length < LEVEL[office];
    const area = slug ? all.find((a) => a.slug === slug) : only && next[0];
    if (slug && !area) throw new ApiError(404, "not_found", t("error.not_found"));
    if (!area) return { path, next, beside };
    path.push({ ...area, only });
    beside = next;
  }
}
const together = (a, b) => ({ tallied: a.tallied + b.tallied, waiting: a.waiting + b.waiting, missing: a.missing + b.missing });

/** `now` is everything the page shows. It is replaced as a whole, so its numbers always belong together. */
let now, order = history.state?.order, inWard;

async function draw(offices) {
  const { path, next, beside } = await areas(), level = LEVEL[office];
  let votes = null, stream = null;
  if (path.length >= level) {
    const home = path[level - 1], here = (await seats({ office, area: home?.id })).items;
    const seat = home ? here.find((s) => s.area.id === home.id) : here[0];
    stream = seat && `/results/stream?${query({ election: election.id, seat: seat.id })}`;
    votes = seat && `/results?${query({ election: election.id, seat: seat.id, area: path.length > level && path.at(-1).id })}`;
  }
  const races = racesIn(election, office, path).catch((error) => { console.error(error); return null; }); // the page is useful without them
  now = { offices, path, next, beside, votes, races: null, result: votes && await api(votes, { newest: true }), spread: null, asOf: Date.now() + clockGap() };
  show(top, results());
  show($("#candidates"), table());
  offerShare();
  if (location.search.includes("shared")) import("./shared.js").then((m) => m.opened("results")).catch(() => {}); // only a count
  const colour = showInside(now, races);
  races.then((found) => { if (!found) return; now.races = found; if (!now.result) change($("#candidates"), table()); });
  if (open.size && now.votes) await looking().then(() => look.fillOpened()).catch(console.error);
  await inWard;
  old = !agree(next, now);
  keepUp((heard, sent) => update(colour, heard, sent), { finished: finished(), number: now.result?.number, more: old }, stream);
}

/** Sharing is for people who have sent a number themselves. The block stays when it is there, so that a tap is never lost. */
async function offerShare() {
  const offer = store.get("sent", 0) > 0 && forms().tallied > 0;
  if (offer && $("#share .share")) return;
  const more = offer && await import("./share-results.js").catch(() => null); // only for them, so the page stays small for everyone
  show($("#share"), more && more.shareResults(() => ({ ...now, election, office, forms: forms() })));
}

const forms = () => now.result ?? now.next.reduce(together, { tallied: 0, waiting: 0, missing: 0 });
const finished = () => election.status === "closed" || (forms().tallied > 0 && forms().waiting + forms().missing === 0);

function results() {
  const { offices, path, result } = now, rows = result ? ranked(result.candidates) : [], far = forms();
  const here = `${officeName(office)}, ${path.at(-1)?.name ?? t("home.kenya")}`;
  return [trail(path, offices),
    result && h("h1", { class: "hide-text" }, here), // the headline is no title: it changes
    (!result || result.missing < result.forms_total) && h("section", { class: "wrap lead", "data-nosnippet": Boolean(result) }, result ? lead(result, rows) : h("h1", {}, h("span", { class: "hide-text" }, `${here}. `), t(`home.choose_${NEXT[path.length]}`))),
    progress(far, result && areaTurnout(result))];
}
/** The candidates of one race, or the parties where there are many races. */
const allParties = { on: false, open: () => { allParties.on = true; change($("#candidates"), table()); } };
const table = () => (now.result ? candidates(ranked(now.result.candidates), order, (name) => {
  order = name;
  history.replaceState({ ...history.state, order }, ""); // loading the page again keeps it
  change($("#candidates"), table());
}, (c) => look?.opened(c)) : now.races ? partyTable(now.races, allParties, election) : []);

// Where the votes are: spread.js, asked for only when somebody opens a candidate, or comes near the polling stations of a ward.
const open = new Map(history.state?.open); // the candidates a person opened, and whether they want every place
let look = null, loading = null;
const page = { open, redraw, table: () => change($("#candidates"), table()), address: (a) => address([...now.path, a]), get now() { return now; }, set now(news) { now = news; } };
const looking = () => { // once, also when a tap and the polling stations need it together
  loading = loading ?? import("./spread.js").then((m) => { look = m.spreadOn(page); return look; }).catch((error) => { loading = null; throw error; });
  return loading;
};
/** Everything with votes changes together. The keyboard stays on the same candidate or place, also when it moved. */
function redraw() {
  const active = document.activeElement, id = active?.dataset.candidate, link = active?.closest(".spread, .stations") && active.getAttribute("href");
  change(top, results());
  page.table();
  offerShare();
  const list = $(".in-ward", inside);
  if (now.spread && list?.querySelector(".stations")) change(list, look.stationRows());
  const same = id ? $(`[data-candidate="${id}"]`) : link && [...document.querySelectorAll(".spread a, .stations a")].find((a) => a.getAttribute("href") === link);
  if (same && same !== document.activeElement) same.focus({ preventScroll: true });
}
$("#candidates").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-candidate], [data-whole], [data-again]");
  if (!button) return;
  try { (look ?? await looking()).tapped(button); } catch (error) { // no connection
    console.error(error);
    if (!look && !$(".bad", button.parentElement)) button.after(message(t("error.page"), "bad"));
  }
});

/** The polling stations of a ward, below its candidates. */
function stations(box) {
  const rows = h("div", { class: "in-ward" });
  show(box, h("h2", {}, t("home.votes_where", { name: now.path[2].name })), rows);
  const fill = () => load(rows, async () => { await (await looking()).spread(); show(rows, look.stationRows()); });
  if (rowsBefore || location.hash === "#places") return fill(); // going to a place in this list
  new IntersectionObserver((seen, watch) => { if (seen.some((x) => x.isIntersecting)) { watch.disconnect(); fill(); } }, { rootMargin: "600px" }).observe(box);
  return null;
}

/** Ask for the votes, a small reply. Only when they changed, ask for the areas too: a long list at most every 5 minutes. */
let areasAt = Date.now(), old = false;
/** The areas come from another reply. If they do not add up to the same number of forms, one of the two was an older copy. */
const agree = (areas, { path, result }) => path.length === 3 || !result || areas.reduce((sum, a) => sum + a.tallied, 0) === result.tallied;
const same = (a, b) => JSON.stringify({ ...a, number: 0 }) === JSON.stringify({ ...b, number: 0 });
async function update(colour, heard, sent) {
  const before = now, { path, votes } = now, v = heard || null, ward = path.length === 3;
  const all = path.length === LEVEL[office] ? sent : null; // the stream sends the whole seat, not a part of it
  const got = all?.results ?? (votes && await api(votes + (v ? `&v=${v}` : "")));
  const result = got && !(got.number < now.result.number) ? got : now.result; // a CDN or another server may be behind
  const news = !same(result, now.result), choose = ward ? now.beside : now.next;
  const fresh = news && now.spread ? await look.askSpread(result.number, v) : { result };
  old = old || news || !votes;
  let newer = null;
  if (all?.areas && !ward) {
    newer = all.areas.items.filter((a) => a.forms_total > 0);
    areasAt = Date.now();
    old = !agree(newer, { path, result });
  } else if (old && choose.length && (choose.length < 13 || Math.abs(Date.now() - areasAt) > 300000)) {
    newer = (await inArea((ward ? path[1] : path.at(-1))?.id, v)).filter((a) => a.forms_total > 0);
    areasAt = Date.now();
    old = news && !agree(newer, { path, result }); // then ask once more
  }
  const races = news || newer ? await racesIn(election, office, path, v ?? result?.number).catch(() => now.races) : now.races; // the map keeps its colours until then
  if (result) now.result.number = result.number;
  if (news || newer) {
    await quiet();
    if (now !== before) { old = true; return { finished: finished(), number: now.result?.number, more: true }; } // somebody opened a candidate meanwhile, with newer votes
    now = { ...now, ...fresh, races, ...(newer && (ward ? { beside: newer } : { next: newer, asOf: areasAt + clockGap() })) };
    inPlace(() => {
      redraw();
      const rows = $(".areas", inside);
      if (newer && rows) change(rows, areaRows(now));
      if (races) colour(races);
    });
  }
  return { finished: finished(), number: now.result?.number, more: old && choose.length > 0 };
}

/** The election, the seat and the places. A step without a link would lead straight back here. */
function trail(path, offices) {
  const back = path.length > 0 && !path[0].only;
  const steps = [[election.slug.startsWith("by-") ? t("home.by_election") : election.name, (back || office !== offices[0]) && `/${election.slug}`], [officeName(office), back && address([])],
    ...path.map((a, i) => [a.name, path[i + 1] && !path[i + 1].only && address(path.slice(0, i + 1))])];
  return h("nav", { class: "trail", "aria-label": t("home.where") }, h("ol", { class: "wrap" }, steps.map(([name, href], i) => h("li", {},
    i === steps.length - 1 ? h("b", { "aria-current": "page" }, name) : href ? h("a", { href }, name) : h("span", {}, name)))));
}

/** Light up one place, on the map and in the list, or none. */
const light = (code) => { for (const a of document.querySelectorAll("[data-code]")) a.classList.toggle("lit", a.dataset.code === code); };
/** The map and its script are 17 KB, and on a phone far down the page: they are loaded when the person comes near. On a wide screen at once. */
function mapIn(box, path, races) {
  let colour = () => {};
  const none = () => { box.hidden = true; }; // the list is enough
  const draw = () => Promise.all([races, import("./area-map.js")]).then(([found, m]) => { colour = m.areaMap(box, path, now.races ?? found, light, none); }).catch(none);
  if (matchMedia("(min-width: 1000px)").matches) draw();
  else new IntersectionObserver((seen, watch) => { if (seen.some((x) => x.isIntersecting)) { watch.disconnect(); draw(); } }, { rootMargin: "400px" }).observe(box);
  return (newer) => colour(newer);
}
const lights = (code) => ({ onpointerenter: (e) => { if (e.pointerType !== "touch") light(code); }, onfocus: () => light(code), onpointerleave: () => light(), onblur: () => light() });
const areaRows = ({ path, next }) => next.map((a) =>
  h("li", {}, h("a", { href: address([...path, a]), "data-code": a.code, ...lights(a.code) }, h("b", {}, a.name), bar(a.tallied, a.waiting + a.missing), h("span", {}, t("progress.short", { tallied: a.tallied, n: a.forms_total })))));

/** Gives what colours the map again. */
function showInside({ path, next }, races) {
  const last = path.at(-1), map = h("div", { id: "map" });
  const colour = mapIn(map, path, races);
  const landing = location.pathname === "/" && path.length === 3; // it stays short: the list is on the ward's own page
  $("#below").classList.toggle("ward", path.length === 3);
  $("#below").classList.toggle("landing", landing);
  if (landing) {
    const { tallied, waiting, missing } = forms();
    show(inside, h("p", { class: "to-list" }, h("a", { class: "button full", href: `${address(path)}#places` }, t("home.all_stations", { n: tallied + waiting + missing }))), map);
  } else if (path.length === 3) {
    const box = h("div");
    show(inside, now.result && box, map);
    if (now.result) inWard = stations(box);
  } else if (!next.length) show(inside);
  else {
    const rows = h("ul", { class: "rows areas", "aria-label": t("progress.list") }, areaRows({ path, next })), long = next.length > 12; // on a phone a long list is a tap away
    show(inside, h("h2", {}, last ? t(`home.in_${last.kind}`, { name: last.name }) : t("home.choose_county")), map,
      long ? h("details", { class: "long-list", open: matchMedia("(min-width: 760px)").matches }, h("summary", {}, t("home.show_list")), rows) : rows);
  }
  return colour;
}

load(top, start).then(() => {
  if (location.hash === "#places") $("h2", inside)?.scrollIntoView(); // the browser looked for it before the page was drawn
  samePlace();
});
