// The shapes of the map, from the files in data/.
const NS = "http://www.w3.org/2000/svg";
export const make = (tag, attrs, into) => {
  const el = document.createElementNS(NS, tag);
  for (const k in attrs) el.setAttribute(k, attrs[k]);
  return into ? into.appendChild(el) : el;
};

/** Turn a file into shapes in thousandths of a degree. */
export function read({ at: [x0, y0, step], arcs, areas }) {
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
export function join(code, name, parts) {
  const seen = new Map();
  for (const p of parts) for (const n of p.arcs) seen.set(n < 0 ? ~n : n, (seen.get(n < 0 ? ~n : n) || 0) + 1);
  const borders = (sides) => [...seen].filter(([, times]) => times === sides).map(([n]) => `M${parts[0].line(n).join("L")}`).join("");
  return { code, name, d: parts.map((p) => p.d).join(""), edge: borders(1), inner: borders(2), spot: parts.map((p) => p.spot).reduce((a, b) => (b[2] > a[2] ? b : a)) };
}
