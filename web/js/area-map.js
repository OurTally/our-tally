// The map of the races inside an area, each in the colour of the party that leads. Where one race covers more than the area,
// the places inside it. The list beside it has every place too, because the map does not know where a few wards are.
import { h, t } from "./common.js";
import { keyList, keyOf, placeWords } from "./races.js";

const NEXT = ["county", "constituency", "ward"];
const get = async (name) => {
  const reply = await fetch(new URL(`../map/data/${name}.json`, import.meta.url));
  if (!reply.ok) throw new Error(name);
  return reply.json();
};

/** Draw into `box`, which gets its full height now, so nothing jumps later. `path` leads to the area shown and `races` is
    what racesIn() gave. `light(code)` lights up a place in the list too, or none. `none` is called when there is no map for
    the area; then `box` is empty. Gives a function that takes newer races. */
export function areaMap(box, path, races, light, none) {
  let known, colours, map;
  const learn = (newer) => {
    known = new Map(newer.places.map((p) => [p.code, p]));
    const of = new Map(keyOf(newer).map((x) => [x.id, x.colour]));
    colours = new Map(newer.places.map((p) => [p.code, p.tie ? "tie" : p.leader ? of.get(newer.one ? p.leader.name : p.leader.party.key) : null]));
  };
  learn(races);
  const said = (area) => (known.has(area.code) ? placeWords(known.get(area.code)) : area.name);
  const inList = (area) => light(races.level === NEXT[Math.min(path.length, 2)] ? area?.code : undefined); // a county and a constituency can have the same code
  let caption = () => ""; // of the place under the pointer or the finger
  const say = (words) => { caption = words; near.textContent = words(); };
  const near = h("p", { class: "near", "aria-live": "polite" });
  const whole = h("button", { type: "button", class: "plain", hidden: true, onclick: () => { map.whole(); whole.hidden = true; say(() => ""); light(); } }, t("map.whole"));
  const unsure = h("p", { class: "soft", hidden: true }, h("i", { class: "striped" }), t("map.unsure"));
  const holder = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  holder.setAttribute("class", "map");
  holder.setAttribute("role", "group");
  holder.setAttribute("aria-label", t("map.about"));
  const key = h("div", {}, keyList(races));
  box.replaceChildren(holder, near, whole, key, unsure,
    h("p", { class: "credit" }, t("map.credit"), " ", h("a", { href: "https://github.com/benaboki/Kenya-County-Assembly-Boundaries" }, "B. and G. Omare, 2017"), ", ",
      h("a", { href: "https://creativecommons.org/licenses/by/4.0/" }, "CC BY 4.0"), `. ${t("map.simplified")}`));
  async function draw() {
    const kenya = await get("kenya"), onMap = new Set(kenya.areas.map((a) => a.c));
    if (path.length && !onMap.has(path[0].code)) throw new Error("not on the map");
    const { createMap } = await import("../map/map.js");
    const drawn = createMap(holder, {
      load: (name) => (name === "kenya" ? Promise.resolve(kenya) : get(name)),
      href: (area) => (known.get(area.code)?.address ?? "#places"),
      colour: (code) => colours.get(code) ?? null,
      label: said,
      pick: (area) => { if (known.has(area.code)) location.assign(known.get(area.code).address); },
      near: (area) => { say(() => (area ? said(area) : "")); inList(area); },
      closer: (area) => { inList(area); say(() => `${said(area)}. ${t("map.again")}`); whole.hidden = false; },
    });
    const { parts } = await drawn.show(path.map((a) => a.code), true, races.level);
    if (!path.length && !parts.some((p) => known.has(p.code))) throw new Error("not on the map");
    map = drawn;
    map.again(); // newer numbers may have come meanwhile
    unsure.hidden = !holder.querySelector(".unsure");
    if (path.length === 3 && !holder.querySelector(".on")) throw new Error("we do not know where this ward is");
  }
  draw().catch(() => { map = null; box.replaceChildren(); none(); }); // the list is enough
  return (newer) => { learn(newer); key.replaceChildren(keyList(newer)); map?.again(); if (map && near.textContent !== caption()) say(caption); };
}
