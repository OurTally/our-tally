// The map: Kenya > county > constituency > ward. No library. It draws shapes and says what was chosen; the page does the rest.
const NS = "http://www.w3.org/2000/svg";
// Pixels from the middle of a place's widest spot to its border. Below SMALL a finger misses it, so the first tap only
// brings the map closer. Below TINY it is hard to hit at all, so a tap close by counts.
const SMALL = 8, TINY = 5, CLOSE = 18;
const FEW = 12; // up to this many places, each one has its name on the map
const make = (tag, attrs, into) => {
  const el = document.createElementNS(NS, tag);
  for (const k in attrs) el.setAttribute(k, attrs[k]);
  return into ? into.appendChild(el) : el;
};

/** Turn a file into shapes in thousandths of a degree. */
function read({ at: [x0, y0, step], arcs, areas }) {
  const lines = arcs.map((a) => {
    let x = a[0], y = a[1];
    const out = [[x, y]];
    for (let i = 2; i < a.length; i += 2) out.push([(x += a[i]), (y += a[i + 1])]);
    return out.map(([px, py]) => `${(x0 + px * step).toFixed(2)} ${(y0 + py * step).toFixed(2)}`);
  });
  const line = (n) => (n < 0 ? [...lines[~n]].reverse() : lines[n]);
  return areas.map((a) => ({
    code: a.c, name: a.n, parent: a.k, park: !!a.p, arcs: a.r.flat(), line,
    spot: [x0 + a.m[0] * step, y0 + a.m[1] * step, a.m[2] * step],
    d: a.r.map((ring) => `M${ring.flatMap((n, i) => line(n).slice(i ? 1 : 0)).join("L")}Z`).join(""),
  }));
}

/** Put wards together: the same fill as one path, the border around them, and the borders between them. */
function join(code, name, parts) {
  const seen = new Map();
  for (const p of parts) for (const n of p.arcs) seen.set(n < 0 ? ~n : n, (seen.get(n < 0 ? ~n : n) || 0) + 1);
  const borders = (sides) => [...seen].filter(([, times]) => times === sides).map(([n]) => `M${parts[0].line(n).join("L")}`).join("");
  return { code, name, d: parts.map((p) => p.d).join(""), edge: borders(1), inner: borders(2), spot: parts.map((p) => p.spot).reduce((a, b) => (b[2] > a[2] ? b : a)) };
}

/**
 * svg      an empty <svg>
 * options  load(name) gives a file of data/ as an object; share(code, level) gives 0 to 1; label(area) the words for a
 *          screen reader; href(area, level) its address; pick(area, level) after a tap; near(area) the area under the
 *          mouse or keyboard, or null; closer(area, level) when the map only came closer to it
 * Returns { show([county, constituency, ward]), whole(), again() }. again() colours it from new shares. show() gives { parts, unsure } for the page's list.
 */
export function createMap(svg, options) {
  const defs = make("defs", {}, svg);
  const unsure = make("pattern", { id: "unsure", width: 7, height: 7, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, defs);
  make("rect", { width: 7, height: 7, class: "u0" }, unsure);
  make("rect", { width: 2, height: 7, class: "u1" }, unsure);
  const back = make("g", { class: "back", "aria-hidden": "true" }, svg);
  const front = make("g", {}, svg);
  const names = make("g", { class: "names", "aria-hidden": "true" }, svg);
  const files = new Map();
  let home, box, items = [], turn = 0, frame, scale = 1, closer = false;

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
  }
  const write = (rows, x, y, size) => {
    const t = make("text", { x, y }, names);
    t.style.fontSize = `${size}px`; // the policy allows styles set here, not in a style attribute
    rows.forEach((s, i) => { make("tspan", { x, y: y + (i - (rows.length - 1) / 2) * size + size * .35 }, t).textContent = s.trim(); });
    return t;
  };
  const words = (name) => name.match(/[^ /-]*[ /-]|[^ /-]+$/g);
  const broken = (name) => (name.length > 11 ? words(name) : [name])
    .reduce((o, s) => (o.length && (o.at(-1) + s).length <= 11 ? [...o.slice(0, -1), o.at(-1) + s] : [...o, s]), []);
  function label() {
    names.replaceChildren();
    const size = 18 / scale, one = items.find((it) => it.a.classList.contains("on"));
    if (items.length <= FEW && !one) return labelAll(size);
    for (const { a, area } of items) {
      const [x, y, r] = area.spot, rows = broken(area.name);
      if (!area.name || (one?.a !== a && Math.max(...rows.map((s) => s.trim().length)) * size * .27 > r * .97 || rows.length * size * .5 > r)) continue;
      write(rows, x, y, size);
    }
  }
  /** With few places every one has its name: inside its shape, a little smaller if it must be, or beside it with a line. */
  function labelAll(size) {
    const [vx, vy, vw, vh] = box, p = svg.createSVGPoint(), used = [], waiting = [], lines = [];
    const inside = (path, x, y) => { p.x = x; p.y = y; return path.isPointInFill(p); };
    const spots = (w, h) => [[-1, -1], [1, 1], [-1, 1], [1, -1], [0, -1], [0, 1], [-1, 0], [1, 0], [-.5, -1], [.5, 1], [-.5, 1], [.5, -1], [0, 0]].map(([a, b]) => [a * w / 2, b * h / 2]);
    const edge = 3 / scale;
    const free = (x, y, w, h) => x - w / 2 > vx + edge && x + w / 2 < vx + vw - edge && y - h / 2 > vy + edge && y + h / 2 < vy + vh - edge
      && used.every((u) => Math.abs(u.x - x) * 2 > u.w + w || Math.abs(u.y - y) * 2 > u.h + h);
    const within = ([x, y], u) => Math.abs(x - u.x) * 2 < u.w && Math.abs(y - u.y) * 2 < u.h;
    const side = ([ax, ay], [bx, by], [x, y]) => Math.sign((bx - ax) * (y - ay) - (by - ay) * (x - ax));
    const cross = (m, n) => side(m[0], m[24], n[0]) !== side(m[0], m[24], n[24]) && side(n[0], n[24], m[0]) !== side(n[0], n[24], m[24]);
    const put = (rows, x, y, one, w, h) => { used.push({ x, y, w, h }); return write(rows, x, y, one); };
    for (const { a, area } of items) {
      const [cx, cy] = area.spot, path = a.querySelector(".fill");
      if (!area.name || cx < vx || cx > vx + vw || cy < vy || cy > vy + vh) continue; // out of sight while the map is closer
      const ways = [[area.name], broken(area.name), words(area.name)].map((rows) => {
        const t = write(rows, 0, 0, size), b = t.getBBox();
        t.remove();
        return { rows, w: b.width, h: b.height * .9 };
      }).filter((way, n, all) => !n || way.rows.length > all[n - 1].rows.length);
      const b = path.getBBox(), inner = [[cx, cy]];
      for (let i = 1; i < 16; i++) for (let k = 1; k < 16; k++) inner.push([b.x + b.width * i / 16, b.y + b.height * k / 16]);
      const at = inner.filter(([x, y]) => inside(path, x, y)).sort((m, n) => Math.hypot(m[0] - cx, m[1] - cy) - Math.hypot(n[0] - cx, n[1] - cy));
      // A letter may touch the border: its white edge keeps it readable.
      const fit = [1, .9, .8].some((k) => ways.some(({ rows, w, h }) => {
        const found = at.find(([x, y]) => free(x, y, w * k, h * k) && spots(w * k * .76, h * k * .7).every(([dx, dy]) => inside(path, x + dx, y + dy)));
        return found && put(rows, ...found, size * k, w * k, h * k);
      }));
      if (!fit) waiting.push({ cx, cy, ways });
    }
    const shapes = items.map((it) => it.a.querySelector(".fill"));
    for (const { cx, cy, ways } of waiting) {
      // Beside all the shapes, as near as it can be, and its line crosses no name and no other line. If there is no such
      // room, over the shapes, and at last anywhere that is clear of the other names.
      let best;
      for (const [clear, uncrossed] of [[true, true], [false, true], [false, false]]) for (let far = 1; far < 30 && !best; far++) for (const { rows, w, h } of ways) for (let n = 0; n < 24 && !best; n++) {
        const turn = n * Math.PI / 12, x = cx + Math.cos(turn) * (far * size * .6 + w / 2), y = cy + Math.sin(turn) * (far * size * .6 + h / 2);
        if (!free(x, y, w, h) || clear && spots(w * 1.1, h * 1.1).some(([dx, dy]) => shapes.some((s) => inside(s, x + dx, y + dy)))) continue;
        const line = Array.from({ length: 25 }, (_, i) => [cx + (x - cx) * i / 24, cy + (y - cy) * i / 24]);
        if (uncrossed && (used.some((u) => line.some((at) => within(at, u))) || lines.some((other) => cross(line, other) || other.some((at) => within(at, { x, y, w, h }))))) continue;
        best = { rows, x, y, w, h, line };
      }
      if (!best) continue;
      const { rows, x, y, w, h } = best, dx = cx - x, dy = cy - y, cut = Math.min(1, w / 2 / Math.abs(dx || 1e-9), h / 2 / Math.abs(dy || 1e-9));
      make("path", { d: `M${cx} ${cy}L${x + dx * cut} ${y + dy * cut}`, class: "to" }, names);
      make("circle", { cx, cy, r: 2.5 / scale }, names);
      lines.push(best.line);
      put(rows, x, y, size, w, h);
    }
  }
  function look(to, jump) {
    const ratio = svg.clientHeight / svg.clientWidth || 1;
    let [x, y, w, h] = to;
    if (h / w < ratio) { y -= (w * ratio - h) / 2; h = w * ratio; } else { x -= (h / ratio - w) / 2; w = h / ratio; }
    const from = box, goal = (box = [x, y, w, h]), start = performance.now();
    cancelAnimationFrame(frame);
    names.replaceChildren();
    if (!from || jump || still.matches) { draw(goal); label(); return; }
    const step = (now) => {
      const t = Math.min(1, (now - start) / 380), e = 1 - (1 - t) ** 3;
      draw(goal.map((v, i) => from[i] + (v - from[i]) * e));
      if (t < 1) frame = requestAnimationFrame(step); else label();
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

  const tone = (el, share) => el.style.setProperty("--s", `${Math.round(share * 100)}%`);
  function faint(shapes, group) {
    for (const s of shapes) make("path", { d: s.d }, group);
  }
  function solid(areas, level) {
    items = areas.map((area) => {
      const a = make("a", { href: options.href(area, level), "aria-label": options.label(area, level), "data-code": area.code, tabindex: -1 }, front);
      tone(make("path", { d: area.d, class: area.edge ? "fill" : "fill line" }, a), options.share(area.code, level));
      if (area.edge) for (const line of ["inner", "edge"]) make("path", { d: area[line], class: line }, a);
      const it = { a, area, level };
      a.addEventListener("click", (e) => tap(e, it, level));
      for (const [on, what] of [["pointerenter", area], ["focus", area], ["pointerleave", null], ["blur", null]]) a.addEventListener(on, (e) => { if (e.pointerType !== "touch") options.near(what, level); });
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
        return options.closer(small.area, level);
      }
    }
    options.pick(it.area, level);
  }

  async function show([county, constituency, ward] = [], jump) {
    const mine = ++turn, kenya = await file("kenya"), inside = county && await file(county);
    if (mine !== turn) return null;
    back.replaceChildren(); front.replaceChildren(); names.replaceChildren(); items = [];
    let unplaced = [], target, parts;
    if (!county) {
      solid(kenya.shapes, "county");
      parts = kenya.shapes;
      target = around([front]);
    } else {
      faint(kenya.shapes, back);
      const all = Object.entries(inside.parts).map(([c, n]) => join(c, n, inside.shapes.filter((s) => s.parent === c)));
      const loose = inside.shapes.filter((s) => !s.code && (constituency ? s.parent === constituency || !s.parent : !s.parent));
      if (!constituency) {
        solid(parts = all, "constituency");
        target = around([front]);
      } else {
        faint(all.filter((a) => a.code !== constituency), back);
        const placed = inside.shapes.filter((s) => s.parent === constituency && s.code);
        unplaced = Object.entries(inside.names).filter(([, [, k]]) => k === constituency).map(([code, [name]]) => ({ code, name, unplaced: true }));
        parts = [...placed, ...unplaced];
        solid(placed, "ward");
        const one = items.find((i) => i.area.code === ward);
        if (one) { one.a.setAttribute("class", "on"); front.append(one.a); }
        svg.classList.toggle("one", !!one);
        target = around(one ? [one.a] : [make("path", { d: all.find((p) => p.code === constituency).d, class: "none" }, back)]);
      }
      const under = make("g", { "aria-hidden": "true" });
      front.prepend(under);
      for (const p of loose) make("path", { d: p.d, class: p.park ? "park" : "unsure" }, under);
    }
    if (!ward || !constituency) svg.classList.remove("one");
    closer = false;
    look(home = target, jump);
    return { parts, unsure: unplaced.length > 0 };
  }
  document.fonts?.ready.then(() => { if (home && box === home) look(home, true); }); // the names are measured in their own letters
  let wide = 0;
  new ResizeObserver(() => { if (home && svg.clientWidth !== wide) { wide = svg.clientWidth; look(home, true); } }).observe(svg);
  const again = () => items.forEach(({ a, area, level }) => { tone(a.querySelector(".fill"), options.share(area.code, level)); a.setAttribute("aria-label", options.label(area, level)); });
  return { show, again, whole: () => { closer = false; look(home); } };
}
