// The names on the map.
import { make } from "./shapes.js";

const FEW = 12; // up to this many places, each one has its name on the map

/** Writes names into the group `names` of `svg`. */
export function writer(svg, names) {
  const write = (rows, x, y, size) => {
    const t = make("text", { x, y }, names);
    t.style.fontSize = `${size}px`; // the policy allows styles set here, not in a style attribute
    rows.forEach((s, i) => { make("tspan", { x, y: y + (i - (rows.length - 1) / 2) * size + size * .35 }, t).textContent = s.trim(); });
    return t;
  };
  const words = (name) => name.match(/[^ /-]*[ /-]|[^ /-]+$/g);
  const broken = (name) => (name.length > 11 ? words(name) : [name])
    .reduce((o, s) => (o.length && (o.at(-1) + s).length <= 11 ? [...o.slice(0, -1), o.at(-1) + s] : [...o, s]), []);
  /** `places` have their names on the map: { area, a }, where `a` holds the shape. `one` is the area that was chosen, if any. */
  function label(places, box, scale, one) {
    const [vx, vy, vw, vh] = box, size = 18 / scale;
    if (places.length <= FEW && !one) return labelAll(places, box, scale, size);
    for (const { area } of places) {
      const [x, y, r] = area.spot, rows = broken(area.name);
      if (!area.name || x < vx || x > vx + vw || y < vy || y > vy + vh) continue;
      if (one !== area && Math.max(...rows.map((s) => s.trim().length)) * size * .27 > r * .97 || rows.length * size * .5 > r) continue;
      write(rows, x, y, size);
    }
  }
  /** With few places every one has its name: inside its shape, a little smaller if it must be, or beside it with a line. */
  function labelAll(places, [vx, vy, vw, vh], scale, size) {
    const p = svg.createSVGPoint(), used = [], waiting = [], lines = [];
    const inside = (path, x, y) => { p.x = x; p.y = y; return path.isPointInFill(p); };
    const spots = (w, h) => [[-1, -1], [1, 1], [-1, 1], [1, -1], [0, -1], [0, 1], [-1, 0], [1, 0], [-.5, -1], [.5, 1], [-.5, 1], [.5, -1], [0, 0]].map(([a, b]) => [a * w / 2, b * h / 2]);
    const edge = 3 / scale;
    const free = (x, y, w, h) => x - w / 2 > vx + edge && x + w / 2 < vx + vw - edge && y - h / 2 > vy + edge && y + h / 2 < vy + vh - edge
      && used.every((u) => Math.abs(u.x - x) * 2 > u.w + w || Math.abs(u.y - y) * 2 > u.h + h);
    const within = ([x, y], u) => Math.abs(x - u.x) * 2 < u.w && Math.abs(y - u.y) * 2 < u.h;
    const side = ([ax, ay], [bx, by], [x, y]) => Math.sign((bx - ax) * (y - ay) - (by - ay) * (x - ax));
    const cross = (m, n) => side(m[0], m[24], n[0]) !== side(m[0], m[24], n[24]) && side(n[0], n[24], m[0]) !== side(n[0], n[24], m[24]);
    const put = (rows, x, y, one, w, h) => { used.push({ x, y, w, h }); return write(rows, x, y, one); };
    for (const { a, area } of places) {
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
    const shapes = places.map((it) => it.a.querySelector(".fill"));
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
  return label;
}
