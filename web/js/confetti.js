// Paper slips that fall over the page. They never take a tap, and are faint over the photo and the box, so that digits stay
// easy to read. Nothing moves for people who asked for no motion, or in a hidden tab.
import { h } from "./common.js";

const KINDS = { small: [14, 2500], level: [50, 5000], name: [64, 7000] }; // how many slips, and for how long (milliseconds)
const MOST = 80; // at one time, so that a cheap phone keeps up and fast answers do not pile up
const COLOURS = ["--green", "--sheet", "--red", "--ink"];
const between = (from, to) => from + Math.random() * (to - from);
let slips = [], canvas = null, last = 0, frames = 0, keepClear = [];

/** A small burst starts at `mark`. The others are a shower, mostly down the two sides. */
export function confetti(kind, mark) {
  if (document.hidden || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const [count, lasts] = KINDS[kind], now = performance.now(), style = getComputedStyle(document.documentElement);
  const from = mark.getBoundingClientRect(), down = innerHeight / 150; // from top to bottom in about 2.5 seconds
  for (let i = 0; i < count && slips.length < MOST; i++) {
    const slip = { w: between(6, 12), h: between(9, 16), turn: between(0, 6), spin: between(-0.12, 0.12), colour: style.getPropertyValue(COLOURS[i % 4]).trim() };
    if (kind === "small") {
      Object.assign(slip, { x: from.left + between(0, from.width), y: from.top + from.height / 2, dx: between(-4, 4), dy: between(-6, -2), fall: between(1.5, 3.5), born: now, dies: now + lasts });
    } else {
      const side = Math.random(), born = now + between(0, lasts - 2500);
      const x = side < 0.42 ? between(0, 0.16) : side < 0.84 ? between(0.84, 1) : between(0, 1);
      Object.assign(slip, { x: x * innerWidth, y: -20, dx: between(-0.4, 0.4), dy: down, fall: down * between(0.8, 1.2), born, dies: born + 2500 });
    }
    slips.push(slip);
  }
  if (canvas) return;
  canvas = h("canvas", { class: "slips", "aria-hidden": "true" });
  document.body.append(canvas);
  last = now;
  requestAnimationFrame(step);
}

function step(now) {
  const k = Math.min(Math.max(now - last, 0) / 16.7, 3), draw = canvas.getContext("2d");
  last = now;
  slips = slips.filter((s) => s.dies > now);
  if (!slips.length) { canvas.remove(); canvas = null; return; }
  if (canvas.width !== innerWidth || canvas.height !== innerHeight) Object.assign(canvas, { width: innerWidth, height: innerHeight });
  if (frames++ % 10 === 0) keepClear = [...document.querySelectorAll(".close-up, #answer, .send, .row-label, .entry")].map((e) => e.getBoundingClientRect());
  draw.setTransform(1, 0, 0, 1, 0, 0);
  draw.clearRect(0, 0, canvas.width, canvas.height);
  for (const s of slips) {
    if (s.born > now) continue;
    s.dy = Math.min(s.dy + 0.25 * k, s.fall);
    s.dx *= 0.985;
    s.x += s.dx * k; s.y += s.dy * k; s.turn += s.spin * k;
    const covers = keepClear.some((r) => s.x > r.left - 12 && s.x < r.right + 12 && s.y > r.top - 12 && s.y < r.bottom + 12);
    const c = Math.cos(s.turn), z = Math.sin(s.turn), flat = Math.cos(s.turn * 2) * 0.7 + 0.3;
    draw.globalAlpha = Math.min(1, (s.dies - now) / 500) * (covers ? 0.1 : 1);
    draw.setTransform(c, z, -z * flat, c * flat, s.x, s.y);
    draw.fillStyle = s.colour;
    draw.fillRect(-s.w / 2, -s.h / 2, s.w, s.h);
  }
  requestAnimationFrame(step);
}
