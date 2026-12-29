// The map: Kenya > county > constituency > ward. No library. It draws shapes and says what was chosen; the page does the rest.
import { join, make, read } from "./shapes.js";
import { writer } from "./names.js";

// Pixels from the middle of a place's widest spot to its border. Below SMALL a finger misses it, so the first tap only
// brings the map closer. Below TINY it is hard to hit at all, so a tap close by counts.
const SMALL = 8, TINY = 5, CLOSE = 18;

const LEVELS = ["county", "constituency", "ward"];

/**
 * svg      an empty <svg>
 * options  load(name) gives a file of data/ as an object: "kenya", "kenya-constituency", "kenya-ward" or the code of a
 *          county; colour(code, level) a CSS colour, "tie", or null when there are no votes; label(area, level) the words
 *          for a screen reader; href(area, level) its address; pick(area, level) after a tap; near(area, level) the area
 *          under the mouse or keyboard, or null; closer(area, level) when the map only came closer to it
 * Returns { show([county, constituency, ward], jump, level), whole(), again() }. `level` is what gets a colour of its own:
 * "county", "constituency" or "ward". Without it, the next one down. again() colours it anew. show() gives
 * { parts, unsure } for the page's list.
 */
export function createMap(svg, options) {
  const defs = make("defs", {}, svg);
  const unsure = make("pattern", { id: "unsure", width: 7, height: 7, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, defs);
  make("rect", { width: 7, height: 7, class: "u0" }, unsure);
  make("rect", { width: 2, height: 7, class: "u1" }, unsure);
  // Broad stripes that lean the other way: not the ones of a ward we cannot place.
  const tie = make("pattern", { id: "tie", width: 8, height: 8, patternUnits: "userSpaceOnUse" }, defs);
  make("rect", { width: 8, height: 8, class: "t0" }, tie);
  make("rect", { width: 3, height: 8, class: "t1" }, tie);
  const back = make("g", { class: "back", "aria-hidden": "true" }, svg);
  const front = make("g", {}, svg);
  const over = make("g", { class: "over", "aria-hidden": "true" }, svg); // stronger borders, above the colours
  const mark = make("g", { class: "mark", "aria-hidden": "true" }, svg); // the place under the pointer once more, above its neighbours
  const names = make("g", { class: "names", "aria-hidden": "true" }, svg);
  const label = writer(svg, names);
  const files = new Map();
  let home, box, items = [], above, pointed = null, turn = 0, frame, scale = 1, closer = false;

  const file = async (name) => {
    if (!files.has(name)) files.set(name, options.load(name).then((f) => ({ ...f, shapes: read(f) })));
    try { return await files.get(name); } catch (e) { files.delete(name); throw e; }
  };
  const still = matchMedia("(prefers-reduced-motion: reduce)");

  function draw([x, y, w, h]) {
    if (!svg.clientWidth) return; // not on the page yet: the observer below draws it when it is
    svg.setAttribute("viewBox", `${x} ${y} ${w} ${h}`);
    scale = svg.clientWidth / w;
    unsure.setAttribute("patternTransform", `rotate(45) scale(${1 / scale})`);
    tie.setAttribute("patternTransform", `rotate(-45) scale(${1 / scale})`);
  }
  /** With many races the names are those of their counties or constituencies, until the map is closer. */
  const write = () => label(above && !closer ? above : items, box, scale, items.find((it) => it.a.classList.contains("on"))?.area);
  function look(to, jump) {
    const ratio = svg.clientHeight / svg.clientWidth || 1;
    let [x, y, w, h] = to;
    if (h / w < ratio) { y -= (w * ratio - h) / 2; h = w * ratio; } else { x -= (h / ratio - w) / 2; w = h / ratio; }
    const from = box, goal = (box = [x, y, w, h]), start = performance.now();
    cancelAnimationFrame(frame);
    names.replaceChildren();
    svg.style.setProperty("--scale", `${svg.clientWidth / w}px`); // the more there is to see, the thinner the borders
    if (!from || jump || still.matches) { draw(goal); write(); return; }
    const step = (now) => {
      const t = Math.min(1, (now - start) / 380), e = 1 - (1 - t) ** 3;
      draw(goal.map((v, i) => from[i] + (v - from[i]) * e));
      if (t < 1) frame = requestAnimationFrame(step); else write();
    };
    frame = requestAnimationFrame(step);
  }
  function around(els) {
    const b = els.map((el) => el.getBBox());
    const x = Math.min(...b.map((r) => r.x)), y = Math.min(...b.map((r) => r.y));
    const w = Math.max(...b.map((r) => r.x + r.width)) - x, h = Math.max(...b.map((r) => r.y + r.height)) - y;
    const pad = Math.max(w, h) * .02;
    return [x - pad, y - pad, w + 2 * pad, h + 2 * pad];
  }

  function tone(el, { area, level }) {
    const colour = options.colour(area.code, level);
    el.classList.toggle("tie", colour === "tie");
    if (colour && colour !== "tie") el.style.setProperty("--c", colour); else el.style.removeProperty("--c");
  }
  const byKeyboard = (a) => { try { return a.matches(":focus-visible"); } catch { return false; } }; // Safari 14 does not know it
  /** A thick border around the place under the pointer, the keyboard or the finger, or the one lit up in the page's list. */
  function outline() {
    const lit = front.querySelector(".lit"), it = pointed || items.find(({ a }) => (lit ? a === lit : a === document.activeElement && byKeyboard(a)));
    mark.replaceChildren();
    if (!it) return;
    for (const line of ["halo", "ring"]) make("path", { d: it.area.d, class: line }, mark);
    tone(make("path", { d: it.area.d, class: "fill" }, mark), it);
    if (it.area.inner) make("path", { d: it.area.inner, class: "inner" }, mark);
  }
  const point = (it) => { pointed = it; outline(); };
  new MutationObserver(outline).observe(front, { subtree: true, attributeFilter: ["class"] });
  function faint(shapes, group) {
    for (const s of shapes) make("path", { d: s.d }, group);
  }
  /** Areas to choose from. `line` is the class of their borders. `key` marks those that the page's list has too. */
  function solid(areas, level, line, key) {
    items = areas.map((area) => {
      const a = make("a", { href: options.href(area, level), "aria-label": options.label(area, level), tabindex: -1 }, front);
      if (key) a.setAttribute("data-code", area.code);
      const it = { a, area, level };
      tone(make("path", { d: area.d, class: area.edge ? "fill" : `fill ${line}` }, a), it);
      if (area.edge) for (const border of ["inner", "edge"]) make("path", { d: area[border], class: border }, a);
      a.addEventListener("click", (e) => tap(e, it, level));
      for (const [on, what] of [["pointerenter", it], ["focus", it], ["pointerleave", null], ["blur", null]]) a.addEventListener(on, (e) => {
        if (e.pointerType === "touch") return;
        point(what);
        options.near(what && area, level);
      });
      a.addEventListener("keydown", (e) => walk(e, it));
      return it;
    });
    if (items[0]) items[0].a.setAttribute("tabindex", 0);
  }
  /** Arrow keys go to the nearest place in that direction. */
  function walk(e, it) {
    const way = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (!way) return;
    e.preventDefault();
    let best, least = Infinity;
    for (const o of items) {
      const dx = o.area.spot[0] - it.area.spot[0], dy = o.area.spot[1] - it.area.spot[1];
      const along = dx * way[0] + dy * way[1], off = Math.abs(dx * way[1] + dy * way[0]);
      if (along > 0 && off <= along * 1.5 && along + 2 * off < least) { least = along + 2 * off; best = o; }
    }
    if (best) { it.a.setAttribute("tabindex", -1); best.a.setAttribute("tabindex", 0); best.a.focus(); }
  }
  function tap(e, it, level) {
    if (e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    if (e.detail && e.pointerType !== "mouse" && !closer) { // a finger, not the keyboard; closer once at most
      const m = svg.getScreenCTM(), far = (o) => Math.hypot(o.area.spot[0] * m.a + m.e - e.clientX, o.area.spot[1] * m.d + m.f - e.clientY);
      const small = items.filter((o) => o.area.spot[2] * scale < (o === it ? SMALL : far(o) < CLOSE ? TINY : 0)).sort((a, b) => far(a) - far(b))[0];
      if (small) {
        const [x, y, r] = small.area.spot, w = svg.clientWidth * r / 24;
        closer = true;
        look([x - w / 2, y - w / 2, w, w]);
        point(small);
        return options.closer(small.area, level);
      }
    }
    options.pick(it.area, level);
  }

  /** All of Kenya, each area of `level` with a colour of its own. */
  function country(kenya, file, level) {
    const placed = file.shapes.filter((s) => s.code);
    solid(placed, level, file === kenya ? "line" : "thin", file === kenya);
    if (file !== kenya) {
      above = kenya.shapes.map((area) => ({ area }));
      for (const { d } of kenya.shapes) make("path", { d, class: "border" }, over);
    }
    return placed;
  }
  /** All wards of a county, each with a colour of its own. */
  function wards(shapes, constituencies) {
    const placed = shapes.filter((s) => s.code);
    solid(placed, "ward", "thin", false);
    above = constituencies.map((area) => {
      const a = make("g", {}, over);
      make("path", { d: area.d, class: "fill" }, a);
      make("path", { d: area.edge, class: "border" }, a);
      return { a, area };
    });
    return placed;
  }
  const missing = (names, inside) => Object.entries(names || {}).filter(([, [, k]]) => !inside || k === inside).map(([code, [name]]) => ({ code, name, unplaced: true }));

  async function show([county, constituency, ward] = [], jump, level = LEVELS[county ? constituency ? 2 : 1 : 0]) {
    const mine = ++turn, name = county || (level === "county" ? "kenya" : `kenya-${level}`);
    const [kenya, inside] = await Promise.all([file("kenya"), file(name)]);
    if (mine !== turn) return null;
    for (const group of [back, front, over, names]) group.replaceChildren();
    items = [];
    above = null;
    point(null);
    let unplaced = [], target, parts, loose = inside.shapes.filter((s) => !s.code);
    if (!county) {
      parts = country(kenya, inside, level);
      unplaced = missing(inside.names);
      target = around([front]);
    } else {
      faint(kenya.shapes, back);
      const all = Object.entries(inside.parts).map(([c, n]) => join(c, n, inside.shapes.filter((s) => s.parent === c)));
      if (!constituency && level === "ward") {
        parts = wards(inside.shapes, all);
        unplaced = missing(inside.names);
        target = around([front]);
      } else if (!constituency) {
        loose = loose.filter((s) => !s.parent);
        solid(parts = all, "constituency", "line", true);
        target = around([front]);
      } else {
        loose = loose.filter((s) => !s.parent || s.parent === constituency);
        faint(all.filter((a) => a.code !== constituency), back);
        solid(parts = inside.shapes.filter((s) => s.parent === constituency && s.code), "ward", "line", true);
        unplaced = missing(inside.names, constituency);
        const one = items.find((i) => i.area.code === ward);
        if (one) { one.a.setAttribute("class", "on"); front.append(one.a); }
        svg.classList.toggle("one", !!one);
        target = around(one ? [one.a] : [make("path", { d: all.find((p) => p.code === constituency).d, class: "none" }, back)]);
      }
    }
    const under = make("g", { "aria-hidden": "true" });
    front.prepend(under);
    for (const p of loose) make("path", { d: p.d, class: p.park ? "park" : "unsure" }, under);
    if (!ward || !constituency) svg.classList.remove("one");
    closer = false;
    look(home = target, jump);
    return { parts: [...parts, ...unplaced], unsure: unplaced.length > 0 };
  }
  document.fonts?.ready.then(() => { if (home && box === home) look(home, true); }); // the names are measured in their own letters
  let wide = 0;
  new ResizeObserver(() => { if (home && svg.clientWidth !== wide) { wide = svg.clientWidth; look(home, true); } }).observe(svg);
  function again() {
    for (const it of items) {
      tone(it.a.querySelector(".fill"), it);
      it.a.setAttribute("aria-label", options.label(it.area, it.level));
    }
    outline();
  }
  return { show, again, whole: () => { closer = false; point(null); look(home); } };
}
