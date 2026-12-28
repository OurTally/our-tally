// The map of the places inside an area. The colour shows only how much is tallied, never a candidate. The list beside it
// has every place too, because the map does not know where a few wards are.
import { h, t } from "./common.js";

const get = async (name) => {
  const reply = await fetch(new URL(`../map/data/${name}.json`, import.meta.url));
  if (!reply.ok) throw new Error(name);
  return reply.json();
};

const byCode = (areas) => new Map(areas.map((a) => [a.code, a]));

/** Draw into `box`, which gets its full height now, so nothing jumps later. `path` leads to the area shown, `areas` are the
    ones to choose from, joined to the map by their code, and `address(area)` is the page of one. `light(code)` lights up a
    place in the list too, or none. `none` is called when there is no map for the area; then `box` is empty. Gives a function that takes newer areas. */
export function areaMap(box, path, areas, address, light, none) {
  let known = byCode(areas), map;
  const counts = (code) => known.get(code) ?? { tallied: 0, forms_total: 0 };
  const said = (area) => {
    const { tallied, forms_total: n } = counts(area.code);
    return n ? t("map.place", { name: area.name, tallied, n }) : area.name;
  };
  let caption = () => ""; // of the place under the pointer or the finger
  const say = (words) => { caption = words; near.textContent = words(); };
  const near = h("p", { class: "near", "aria-live": "polite" });
  const whole = h("button", { type: "button", class: "plain", hidden: true, onclick: () => { map.whole(); whole.hidden = true; say(() => ""); light(); } }, t("map.whole"));
  const unsure = h("p", { class: "soft", hidden: true }, h("i", { class: "striped" }), t("map.unsure"));
  const holder = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  holder.setAttribute("class", "map");
  holder.setAttribute("role", "group");
  holder.setAttribute("aria-label", t("map.about"));
  box.replaceChildren(holder, near, whole,
    h("p", { class: "scale", "aria-hidden": "true" }, h("span", {}, t("map.none")), h("i"), h("span", {}, t("map.all"))), unsure,
    h("p", { class: "credit" }, t("map.credit"), " ", h("a", { href: "https://github.com/benaboki/Kenya-County-Assembly-Boundaries", rel: "noopener" }, "B. and G. Omare, 2017"), ", ",
      h("a", { href: "https://creativecommons.org/licenses/by/4.0/", rel: "noopener" }, "CC BY 4.0"), `. ${t("map.simplified")}`));
  async function draw() {
    const kenya = await get("kenya"), onMap = new Set(kenya.areas.map((a) => a.c));
    if (path.length ? !onMap.has(path[0].code) : !areas.some((a) => onMap.has(a.code))) throw new Error("not on the map");
    const files = { kenya, ...(path.length && { [path[0].code]: await get(path[0].code) }) };
    const { createMap } = await import("../map/map.js");
    const drawn = createMap(holder, {
      load: async (name) => files[name],
      href: (area) => (known.has(area.code) ? address(known.get(area.code)) : "#places"),
      share: (code) => { const { tallied, forms_total: n } = counts(code); return n ? tallied / n : 0; },
      label: said,
      pick: (area) => { if (known.has(area.code)) location.assign(address(known.get(area.code))); },
      near: (area) => { say(() => (area ? said(area) : "")); light(area?.code); },
      closer: (area) => { light(area.code); say(() => `${said(area)}. ${t("map.again")}`); whole.hidden = false; },
    });
    await drawn.show(path.map((a) => a.code), true);
    map = drawn;
    map.again(); // newer numbers may have come meanwhile
    unsure.hidden = !holder.querySelector(".unsure");
    if (path.length === 3 && !holder.querySelector(".on")) throw new Error("we do not know where this ward is");
  }
  draw().catch(() => { map = null; box.replaceChildren(); none(); }); // the list is enough
  return (newer) => { known = byCode(newer); map?.again(); if (map && near.textContent !== caption()) say(caption); };
}
