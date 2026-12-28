// How the votes are spread: a candidate's votes in every place inside this one, and the polling stations of a ward.
import { shortName } from "./called.js";
import { api, ApiError, bar, h, message, num, status, t } from "./common.js";
import { ranked, share } from "./lead.js";
import { inPlace } from "./live.js";

const FEW = 10, LONG = 30; // from 30 polling stations on, the places of a ward are closed
const votesText = (n) => t("lead.votes", { n, text: num(n) });
const all = (item) => Object.values(item.votes ?? {}).reduce((sum, n) => sum + (n ?? 0), 0);
/** The row that opens below a candidate: where their votes are, most votes first. `address` gives the page of an area. */
function votesOf(c, spread, { whole, address }) {
  const { items, inside } = spread, sum = (k) => items.reduce((n, x) => n + x[k], 0);
  const known = items.filter((x) => Number.isInteger(x.votes?.[c.candidate])).sort((a, b) => b.votes[c.candidate] - a.votes[c.candidate]);
  const streams = new Map(); // one place can have several polling stations, called streams
  for (const x of items) streams.set(x.place, (streams.get(x.place) ?? 0) + 1);
  const shown = whole ? known : known.slice(0, FEW);
  return [
    h("p", {}, t("progress.some", { tallied: sum("tallied"), n: sum("forms_total") })),
    h("ul", {}, shown.map((x) => {
      const votes = x.votes[c.candidate], here = all(x);
      const name = inside === "stations" && streams.get(x.place) > 1 ? t("spread.stream", { name: x.name, n: x.stream, all: streams.get(x.place) }) : x.name;
      return h("li", {}, h("a", { href: inside === "stations" ? x.address : address(x) }, h("b", {}, name), h("span", {}, votesText(votes)),
        bar(votes, here - votes), h("span", { class: "soft" }, here > 0 && t("spread.share", { share: share(votes, here) }))));
    })),
    known.length > shown.length && h("button", { type: "button", class: "full", "data-whole": c.candidate }, t("spread.all", { n: known.length }))];
}

/** The two that lead in the ward and the others, each with its own look. No colours: they would look like parties. */
function split(item, two, rows) {
  const votes = two.map((c) => item.votes[c.candidate]), rest = rows.slice(2).map((c) => item.votes[c.candidate]);
  const empty = rest.filter((n) => !Number.isInteger(n)).length, others = empty && empty === rest.length ? null : rest.reduce((sum, n) => sum + (n ?? 0), 0);
  const parts = [...votes, ...(rest.length ? [others] : [])], line = h("span", { class: "split", "aria-hidden": "true" });
  parts.forEach((n, i) => {
    if (!n) return;
    const part = h("span", { class: `part-${i}` });
    part.style.setProperty("flex-grow", n);
    line.append(part);
  });
  const names = [...two.map((c) => shortName(c, rows)), t("spread.others")];
  return [h("span", { class: "words" }, parts.map((n, i) => h("span", {},
    n === null || n === undefined ? t("spread.no_number", { name: names[i] }) : [`${names[i]} `, h("b", {}, num(n))])),
    empty > 0 && empty < rest.length && h("span", { class: "soft" }, t("spread.empty", { n: empty }))), all(item) > 0 && line];
}

/** The votes at one place: null for a candidate without any number there. */
function together(streams) {
  const votes = {};
  for (const x of streams) for (const [who, n] of Object.entries(x.votes ?? {})) votes[who] = Number.isInteger(n) ? (votes[who] ?? 0) + n : votes[who] ?? null;
  return { votes };
}

/** Every polling station of a ward, by place. `rows` are its candidates, most votes first. */
function pollingStations({ items }, rows) {
  const two = rows.slice(0, 2), places = new Map();
  for (const x of items) places.set(x.place, [...(places.get(x.place) ?? []), x]);
  const line = (x, name) => h("a", { href: x.address }, h("span", { class: "name" }, name),
    x.votes ? split(x, two, rows) : status(x.missing ? "missing" : "waiting"));
  const place = (streams) => {
    const { name } = streams[0], all = streams.length, tallied = streams.filter((x) => x.votes).length;
    if (all === 1) return line(streams[0], h("b", {}, name));
    const inside = h("ul", {}, streams.map((x) => h("li", {}, line(x, t("spread.stream_only", { n: x.stream, all })))));
    return items.length < LONG ? [h("h3", {}, name), inside]
      : h("details", {}, h("summary", {}, h("span", { class: "name" }, h("b", {}, name), h("span", { class: "soft" }, t("progress.of", { tallied, n: all }))),
        tallied > 0 && split(together(streams), two, rows)), inside);
  };
  const key = [...two.map((c) => shortName(c, rows)), rows.length > 2 && t("spread.others")].filter(Boolean);
  return [
    items.some((x) => x.votes) && h("p", { class: "key", "aria-hidden": "true" }, key.map((name, i) => h("span", {}, h("i", { class: `part-${i}` }), name))),
    h("ul", { class: "rows stations" }, [...places.values()].map((streams) => h("li", {}, place(streams))))];
}

/** The rules for its look come with it, so that nobody waits for them who opens nothing. */
const looks = new Promise((done) => {
  const link = h("link", { rel: "stylesheet", href: new URL("../css/spread.css", import.meta.url).href });
  link.onload = link.onerror = done;
  document.head.append(link);
});

/** `page` is the results page: what it shows `now`, the candidates that are `open`, and how it draws again. */
export function spreadOn(page) {
  const { open } = page;
  let asking = null, trouble = "";
  /** The reply also has the results of the same moment, so the numbers below a candidate add up to the one beside the name. */
  async function askSpread(number = 0, v = null) {
    for (let tries = 0; ; tries += 1) { // it may get an answer that was kept from just before the news
      const [{ result, ...spread }] = await Promise.all([api(page.now.votes.replace("?", "/spread?") + (v ? `&v=${v}` : ""), { newest: true }), looks]);
      if (!(result.number < Math.max(number, page.now.result.number))) return { result, spread }; // the page never goes back to older votes
      if (tries === 2) throw new ApiError(503, "older", t("error.page"));
      await new Promise((done) => { setTimeout(done, 2500); });
    }
  }
  /** One request at a time, also when a tap and the polling stations need it together. */
  function spread() {
    if (page.now.spread) return looks;
    asking = asking ?? askSpread().then((news) => {
      page.now = { ...page.now, ...news };
      inPlace(page.redraw);
    }).finally(() => { asking = null; });
    return asking;
  }
  function opened(c) {
    if (!open.has(c.candidate)) return null;
    return h("tr", { class: "spread" }, h("td", { colspan: 3 }, page.now.spread ? votesOf(c, page.now.spread, { whole: open.get(c.candidate), address: page.address })
      : trouble ? [message(trouble, "bad"), h("button", { type: "button", "data-again": true }, t("button.again"))]
        : h("p", { class: "wait", role: "status" }, t("wait.loading"))));
  }
  async function fillOpened() {
    trouble = "";
    page.table();
    try { await spread(); } catch (error) {
      if (!(error instanceof ApiError)) console.error(error);
      trouble = error instanceof ApiError ? error.message : t("error.page");
    }
    page.table();
  }
  function tapped(button) {
    if (button.dataset.again !== undefined) return fillOpened();
    const id = button.dataset.candidate ?? button.dataset.whole, row = button.closest("tr"), whole = Boolean(button.dataset.whole);
    if (whole || !open.delete(id)) open.set(id, whole);
    history.replaceState({ ...history.state, open: [...open] }, ""); // coming back keeps it
    if (whole) {
      const n = row.querySelectorAll("li").length, longer = opened({ candidate: id });
      row.replaceWith(longer);
      return longer.querySelectorAll("a")[n]?.focus({ preventScroll: true });
    }
    button.setAttribute("aria-expanded", String(open.has(id)));
    if (!open.has(id)) return row.nextElementSibling.remove();
    row.after(opened({ candidate: id })); // only this row, so nothing else moves
    return page.now.spread ? null : fillOpened();
  }
  return { askSpread, spread, opened, fillOpened, tapped, stationRows: () => pollingStations(page.now.spread, ranked(page.now.result.candidates)) };
}
