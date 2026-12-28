// The top of a results page: who is ahead, how much is tallied, and every candidate's exact votes.
import { firstAndLast, shortName } from "./called.js";
import { bar, h, num, t, when } from "./common.js";
import { drawn } from "./pen.js";

/** A number for a headline: 4.53 million, about 209,000, or exact below 10,000. Tables always show the exact number. */
function rounded(n) {
  if (n < 10000) return { text: num(n) };
  const step = 10 ** (String(n).length - 3), near = Math.round(n / step) * step;
  return near >= 1e6 ? { text: (near / 1e6).toFixed(2), million: true } : { text: num(near), about: true };
}
export function inWords(n) {
  const { text, million, about } = rounded(n);
  return million ? t("number.million", { n: text }) : about ? t("number.about", { n: text }) : text;
}

/** A share of the votes. 0 and 100 are only said when they are exact. app/words.py says the same. */
export function share(votes, all) {
  if (!votes) return "0%";
  if (votes * 1000 < all) return t("share.under");
  const tenths = votes === all ? 1000 : Math.min(999, Math.floor((2000 * votes + all) / (2 * all)));
  return `${Math.floor(tenths / 10)}.${tenths % 10}%`;
}
const sum = (rows) => rows.reduce((n, c) => n + c.votes, 0);
/** With a number of one candidate only, nobody knows a share or a lead. */
const compared = (rows) => rows.length === 1 || (rows.length > 1 && rows[1].votes !== null);
const shareOf = (c, rows) => (c.votes !== null && compared(rows) ? share(c.votes, sum(rows)) : "");
const noNumber = (c) => c.stations_without_a_number > 0 && t("home.no_number", { n: c.stations_without_a_number });

/** The first, the second and everyone else in one thin line. The words beside it say the same. */
function line(parts) {
  const node = h("p", { class: "line", "aria-hidden": "true" });
  for (const n of parts.filter(Boolean)) {
    const part = h("span");
    part.style.setProperty("flex-grow", n);
    node.append(part);
  }
  return node;
}

/** The candidates as the API gives them, most votes first. Without a number on any form `votes` is null, never 0, and they come last. */
export const ranked = (candidates) => candidates
  .map((c, i) => ({ ...c, order: i + 1, votes: (c.people_confirmed ?? c.ai_agreed ?? null) === null ? null : (c.people_confirmed ?? 0) + (c.ai_agreed ?? 0) }))
  .sort((a, b) => (b.votes ?? -1) - (a.votes ?? -1) || a.order - b.order);

function headline(rows, forms) {
  if (!forms) return t("lead.no_forms");
  if (!rows.length || !rows[0].votes) return t("lead.no_votes", { n: forms });
  const votes = t("lead.votes", { n: rows[0].votes, text: num(rows[0].votes) });
  if (rows.length === 1) return t("lead.only", { name: shortName(rows[0], rows), votes });
  if (!compared(rows)) return t("lead.alone", { name: shortName(rows[0], rows), votes });
  const level = rows.filter((c) => c.votes === rows[0].votes).length;
  if (level === 2) return t("lead.tie", { first: shortName(rows[0], rows), second: shortName(rows[1], rows), votes });
  if (level > 2) return t("lead.tie_more", { n: level, votes });
  const gap = rows[0].votes - rows[1].votes;
  const [before, after] = t("lead.leads", { name: shortName(rows[0], rows), gap: "\n" }).split("\n");
  return [before, h("span", { class: "gap" }, t("lead.votes", { n: gap, text: inWords(gap) })), after];
}

export function lead(result, rows) {
  const two = rows.length > 1 && rows[0].votes > rows[1].votes ? rows.slice(0, 2) : []; // in a tie the headline has the number
  const all = sum(rows);
  let totals = two.map((c) => (c.votes === null ? { text: "–" } : rounded(c.votes)));
  const same = two.length > 0 && totals[0].text === totals[1].text && totals[0].million === totals[1].million;
  if (same) totals = two.map((c) => ({ text: num(c.votes) })); // the headline names a lead, so the numbers must show it
  return [
    h("p", { class: "headline" }, headline(rows, result.forms_total - result.missing)),
    two.length > 0 && h("ol", { class: totals.some((x) => x.text.length > 5) ? "two long" : "two" }, two.map((c, i) => h("li", {},
      h("span", { class: "who" }, firstAndLast(c, rows)),
      h("span", { class: "big" }, c.votes === null ? h("b", { "aria-hidden": "true" }, "–")
        : [h("span", { class: "hide-text" }, t("lead.votes", { n: c.votes, text: num(c.votes) })), numeral(totals[i])]),
      h("b", { class: "share-of" }, c.votes === null ? noNumber(c) : shareOf(c, rows))))),
    two.length > 0 && compared(rows) && line([two[0].votes, two[1].votes, all - two[0].votes - two[1].votes]),
    result.tallied > 0 && h("p", { class: "off" }, t("home.not_official"), result.updated_at && ` ${t("home.updated", { time: when(result.updated_at) })}`)];
}
function numeral({ text, million, about }) {
  const [whole, part] = text.split("."), draw = (digits) => drawn(0, { text: digits, hidden: true });
  const small = (name) => h("small", { "aria-hidden": "true" }, t(name));
  return [about && small("number.about_only"), draw(whole), part && [h("i", { class: "point" }), draw(part)], million && small("number.million_only")];
}

/** How much is tallied. Percent is rounded down, so 100% is never shown while one form is left. */
export function tallyWords({ tallied, waiting, missing }) {
  const n = tallied + waiting + missing, percent = Math.floor((100 * tallied) / n);
  return tallied === n ? t("progress.all", { n }) : !tallied ? t("progress.none", { n })
    : n > 999 && percent > 0 ? t("progress.percent", { percent }) : t("progress.some", { tallied, n });
}

/** Every form is tallied, waiting or missing. */
export function progress({ tallied, waiting, missing }, votes, turnout) {
  const n = tallied + waiting + missing;
  if (!n) return null;
  const rest = [waiting > 0 && t("progress.waiting", { text: inWords(waiting) }), missing > 0 && t("progress.missing", { text: inWords(missing) })].filter(Boolean).join(", ");
  return h("section", { class: "progress", "data-nosnippet": true }, h("div", { class: "wrap" }, h("h2", {}, tallyWords({ tallied, waiting, missing })), bar(tallied, waiting + missing),
    rest && missing < n && h("p", {}, `${rest.charAt(0).toUpperCase()}${rest.slice(1)}. `, votes && t("progress.can_change")), turnout)); // all missing: the title says it
}

/** For an area: the turnout, and behind a tap what it was worked out from. The API gives it only from forms that have every figure it needs. */
export function areaTurnout(r) {
  if (r.turnout === null || r.turnout === undefined || !r.turnout_forms) return null;
  return h("details", { class: "turnout" }, h("summary", {}, t("turnout.all", { percent: Math.floor(r.turnout * 100 + 1e-9) })),
    h("p", {}, t("turnout.from", { forms: r.turnout_forms, n: r.forms_total, voted: r.voted, registered: r.turnout_registered_voters })),
    r.over_register > 0 && h("p", {}, t("turnout.over_forms", { n: r.over_register })));
}

/** `order` is most_votes or ballot_order, or nothing when the person did not choose. `choose` is called with the one they tap.
    `opened(c)` gives the row below a candidate that the person opened, or nothing. `file` is the address of all the numbers. */
export function candidates(rows, order, choose, opened, file) {
  if (!rows.length) return [];
  const counted = rows[0].votes > 0, now = counted ? order ?? "most_votes" : "ballot_order";
  const all = sum(rows), shown = now === "most_votes" ? rows : [...rows].sort((a, b) => a.order - b.order);
  const buttons = ["most_votes", "ballot_order"].map((name) =>
    h("button", { type: "button", "aria-pressed": String(name === now), onclick: () => choose(name) }, t(`home.${name}`)));
  const body = h("tbody", {}, shown.map((c) => [c, counted && opened(c)]).map(([c, below]) => [h("tr", {}, h("th", { scope: "row" }, counted
      ? h("button", { type: "button", "aria-expanded": String(Boolean(below)), "data-candidate": c.candidate }, h("span", { class: "called" }, c.name), c.party && h("span", { class: "soft" }, c.party))
      : [c.name, c.party && h("span", { class: "soft" }, c.party)],
      counted && noNumber(c) && h("span", { class: "soft" }, noNumber(c))),
    counted && [h("td", {}, h("b", {}, c.votes === null ? "–" : num(c.votes))), h("td", {}, shareOf(c, rows))]), below]));
  return [
    h("div", { class: "heading" }, h("h2", {}, t("home.candidates")), counted && h("div", { class: "orders", role: "group", "aria-label": t("home.order") }, buttons)),
    h("table", {}, counted && h("thead", {}, h("tr", {}, ["home.candidate", "home.votes", "home.share"].map((name) => h("th", { scope: "col" }, t(name))))), body,
      counted && h("tfoot", {}, h("tr", {}, h("th", { scope: "row" }, t("home.valid")), h("td", {}, h("b", {}, num(all))), h("td")))),
    counted && h("a", { class: "tap", href: file }, t("home.file"))];
}
