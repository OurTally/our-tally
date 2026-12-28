// One stream of a place, and its forms. A person who came for one seat goes straight to its form when we have it.
import { $, api, formStatus, h, load, officeName, query, show, t } from "./common.js";
import FORMS from "../text/en/forms.js";
import { addText } from "./text.js";

addText(FORMS);
const box = $("#station");

load(box, async () => {
  const s = await api(`/stations/${encodeURIComponent(box.dataset.id)}`);
  const office = box.dataset.office, wanted = office && s.forms.find((f) => f.seat === office);
  if (wanted?.id) return location.reload(); // the form has arrived, and has this same address
  const forms = wanted ? [wanted] : s.forms;
  const others = s.streams > 1 && await otherStreams(s, office);
  show(box, h("div", { class: others ? "sides" : null }, h("div", {},
    h("h1", {}, s.name),
    h("p", {}, [s.streams > 1 && t("station.stream_of", { n: s.stream, all: s.streams }), t("find.in", { ward: s.ward.name, county: s.county.name })].filter(Boolean).join(". ")),
    Number.isInteger(s.registered_voters) && h("p", { class: "soft" }, t("station.voters", { n: s.registered_voters })),
    h("ul", { class: "rows" }, forms.map((f) => {
      const name = h("b", {}, officeName(f.seat));
      return f.votes_status
        ? h("li", {}, h("a", { href: f.address }, name, formStatus(f.votes_status)))
        : h("li", { class: "row" }, name, h("span", {}, t("status.missing")));
    }))),
    others && h("div", { class: "beside" }, others)));
});

/** The other streams of a big place, so a person who opened the wrong one is a tap from the right one. */
async function otherStreams(s, office) {
  const { items } = await api(`/places?${query({ election: s.election_id, area: s.ward?.id, q: s.name, office })}`);
  const place = items.find((p) => p.stations.some((x) => x.id === s.id));
  return place && [h("h2", {}, t("station.others")), h("ul", { class: "rows" }, place.stations.filter((x) => x.id !== s.id).map((x) =>
    h("li", {}, h("a", { href: office ? x.address : `/station/${encodeURIComponent(x.id)}` }, t("station.stream_of", { n: x.stream, all: s.streams })))))];
}
