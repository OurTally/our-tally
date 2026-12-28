// Where people vote: found by name, or listed inside a ward. A place with several streams is shown once.
import { api, bar, h, query, status, t } from "./common.js";

/** The places that fit `values`, or null when there is none. `election`: a name to show under each place. */
export async function placesList(values, election) {
  const rows = h("ul", { class: "rows" }), more = h("button", { type: "button" }, t("button.more"));
  const add = async (cursor) => {
    const reply = await api(`/places?${query({ ...values, cursor })}`);
    rows.append(...reply.items.map((p) => place(p, values.q, election)));
    more.hidden = !reply.next_cursor;
    more.onclick = async () => {
      more.disabled = true;
      try { await add(reply.next_cursor); more.textContent = t("button.more"); }
      catch (error) { more.textContent = t("button.failed", { error: error.message }); }
      more.disabled = false;
    };
    return reply.items.length;
  };
  const n = await add();
  return n ? { found: n, nodes: [rows, more] } : null;
}

function place(p, q, election) {
  const name = h("span", { class: "place-name" }, h("b", {}, p.name), q && h("span", { class: "soft" }, t("find.in", { ward: p.ward, county: p.county })),
    election && h("span", { class: "soft" }, election),
    Number.isInteger(p.registered_voters) && h("span", { class: "soft" }, t("station.voters", { n: p.registered_voters })));
  const address = (s) => s.address;
  if (p.stations.length === 1) return h("li", {}, h("a", { href: address(p.stations[0]) }, name, howFar(p.stations[0])));
  const all = p.stations.length;
  return h("li", {}, h("details", {}, h("summary", {}, name, h("span", { class: "status" }, p.tallied === all ? t("status.tallied") : t("progress.of", { tallied: p.tallied, n: all }))),
    h("ul", { class: "streams" }, p.stations.map((s) => h("li", {}, h("a", { href: address(s) }, h("span", {}, t("station.stream_of", { n: s.stream, all })), howFar(s)))))));
}

/** A bar with its words, or only a word for a place with one form. */
export function howFar({ tallied, waiting, missing }) {
  const n = tallied + waiting + missing;
  if (!n) return null;
  if (n === 1) return status(tallied ? "tallied" : waiting ? "waiting" : "missing");
  return h("span", { class: "how-far" }, bar(tallied, waiting + missing), h("span", {}, t("progress.of", { tallied, n })));
}
