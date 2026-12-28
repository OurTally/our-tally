// Shared by every page. API values reach the page only through textContent, never as HTML.
import { hasText, num, t } from "./text.js";
export { num, t };

export const $ = (selector, root = document) => root.querySelector(selector);
const kept = $(".menu a[href^='/find']")?.search ?? ""; // the election and seat a person chose

/** Make an element: h("p", {class: "x", onclick: f}, "text", child). Text always becomes a text node. */
export function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : name === "href" && /^\/(find|help)$/.test(value) ? value + kept : value);
  }
  if (tag === "a" && webLink(props.href) && node.host !== location.host) { // another website: ours stays open
    node.target = "_blank";
    node.rel = "noopener";
  }
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

export const show = (node, ...children) => node.replaceChildren(...children.flat(Infinity).filter(Boolean));

const SVG = "http://www.w3.org/2000/svg";
export function svg(tag, attributes, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.append(...children);
  return node;
}

export class ApiError extends Error {
  constructor(status, code, message, retryAfter = 0) {
    super(message);
    Object.assign(this, { status, code, retryAfter });
  }
}

export function newKey() {
  return [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

let gap = 0;
/** How far this phone's clock is behind the server, in milliseconds. Phone clocks are often wrong. */
export const clockGap = () => gap;

/** Call the API. Returns the JSON reply, or null when there is none (204). Status 0 means no connection.
    `newest` asks the server even when this phone has a copy from a moment ago. `nothing` hears why there is none. */
export async function api(path, { method = "GET", body, key, newest, nothing } = {}) {
  const headers = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") headers["Idempotency-Key"] = key ?? newKey();
  let reply;
  try {
    reply = await fetch(path, {
      method, headers, credentials: "same-origin", signal: AbortSignal.timeout(30000),
      body: body === undefined ? undefined : JSON.stringify(body), cache: newest ? "no-cache" : "default",
    });
  } catch {
    throw new ApiError(0, "offline", t("error.offline"));
  }
  const serverTime = Date.parse(reply.headers.get("Date") ?? "");
  if (serverTime) gap = serverTime - Date.now();
  if (reply.status === 204) { nothing?.(reply.headers.get("Nothing-Left")); return null; }
  const data = await reply.json().catch(() => null);
  if (reply.ok) return data;
  const wait = Number(reply.headers.get("Retry-After")) || 0;
  const code = data?.code ?? data?.detail?.code ?? "";
  throw new ApiError(reply.status, code, plainError(reply.status, code, wait), wait);
}

function plainError(status, code, wait) {
  if (status === 404) return t("error.not_found");
  if (status === 429) return wait > 5400 ? t("error.too_many_hours", { n: Math.ceil(wait / 3600) }) : t("error.too_many", { n: Math.max(1, Math.ceil(wait / 60)) });
  if (hasText(`error.${code}`)) return t(`error.${code}`);
  if (status === 503) return t("error.paused");
  if (status >= 500) return t("error.server");
  return t("error.refused");
}

const clock = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Africa/Nairobi", day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit",
});
const calendar = new Intl.DateTimeFormat("en-GB", { timeZone: "Africa/Nairobi", day: "numeric", month: "long", year: "numeric" });
export const moment = (iso) => clock.format(new Date(iso));
export const when = (iso) => (iso ? t("time.nairobi", { time: moment(iso) }) : "");
export const day = (iso) => (iso ? calendar.format(new Date(iso)) : "");

export const OFFICES = ["president", "governor", "senator", "woman_representative", "mp", "mca"];
export const officeName = (office) => (OFFICES.includes(office) ? t(`office.${office}`) : office);

export function fieldName(field, candidates = []) {
  const order = /^candidate_(\d+)$/.exec(field)?.[1];
  if (order) return candidates.find((c) => c.candidate === field)?.name ?? t("field.candidate", { n: order });
  return hasText(`field.${field}`) ? t(`field.${field}`) : sentence(field.replace(/^detail_/, ""));
}
export const sentence = (code) => {
  const text = String(code).replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};

/** `counted`: a reviewer can let a form count although it has more votes than voters. */
export function flagName(flag, counted) {
  if (flag === "over_register" && counted) return t("flag.over_register_counted");
  return hasText(`flag.${flag}`) ? t(`flag.${flag}`) : sentence(flag);
}

/** A number as people should see it. A blank box is never shown as zero. */
export function valueText(cell) {
  if (cell?.mark === "written") return cell.value === null || cell.value === undefined ? cell.as_written : num(cell.value);
  return t(`mark.${cell?.mark ?? "being_checked"}`);
}

/** What the form shows when it is not simply the number, such as "1O4". */
export function writtenAs(cell) {
  if (cell?.mark !== "written" || !cell.as_written) return "";
  const bare = cell.as_written.replace(/^[\s\-_–—]*0*(?=\d)/, ""); // dashes and zeros in front only fill the box
  return bare === String(cell.value) ? "" : cell.as_written;
}

export const status = (name) => h("span", { class: `status ${name}` }, t(`status.${name}`));
/** A progress bar: filled is done, empty is not yet. Always with words beside it. */
export function bar(done, rest) {
  const node = h("span", { class: "bar", "aria-hidden": "true" });
  for (const [look, n] of [["done", done], ["", rest]]) {
    if (!n) continue;
    const part = h("span", { class: look });
    part.style.setProperty("flex-grow", n);
    node.append(part);
  }
  return node;
}
const FORM_STATUS = {
  ai_agreed: "tallied", people_confirmed: "tallied", under_review: "review", needs_people: "checking", escalated: "checking", not_usable: "unusable",
};
export const formStatus = (votesStatus) => status(FORM_STATUS[votesStatus] ?? "waiting");

export const message = (text, kind = "") => h("p", { class: `message ${kind}`, role: kind === "bad" ? "alert" : "status" }, text);

/** Fill a part of the page. Shows a short wait text, and a "Try again" button if loading fails. What the server wrote
    stays until the newest numbers are here, and also when they cannot be loaded: then it says that they may be old. */
export async function load(node, work, waitText = t("wait.loading")) {
  const written = $("[data-server]", node);
  if (!written) show(node, h("p", { class: "wait", role: "status" }, waitText));
  try {
    await work();
  } catch (error) {
    if (!(error instanceof ApiError)) console.error(error);
    const text = error instanceof ApiError ? error.message : t("error.page");
    if (written?.isConnected) {
      const again = h("div", { class: "wrap" }, message(`${text} ${t("error.older")}`, "bad"),
        h("button", { type: "button", onclick: () => { again.remove(); load(node, work, waitText); } }, t("button.again")));
      return node.prepend(again);
    }
    show(node, message(text, "bad"), error.status === 404
      ? h("p", {}, h("a", { href: "/" }, t("error.go_home")))
      : h("button", { type: "button", onclick: () => load(node, work, waitText) }, t("button.again")));
  }
}

/** Lists arrive either bare or inside one named key, next to the paging cursor. */
export const list = (reply) => (Array.isArray(reply) ? reply : Object.values(reply ?? {}).find(Array.isArray) ?? []);

/** The newest election first. One that is still being set up comes last and says so. */
export const openElections = async () =>
  list(await api("/elections")).filter((e) => e.status !== "draft").sort((a, b) => b.held_on.localeCompare(a.held_on)); // a draft is still being set up

export const params = () => new URLSearchParams(location.search);
/** The names in the address of a results page: election, office, county, constituency, ward. None on the first page. */
export const named = () => (/^\/(20\d\d|by-election-)/.test(location.pathname) ? location.pathname.split("/").filter(Boolean) : []);
/** The address of a results page. `path` holds the areas, from the county down. */
export const resultsPage = (election, office, path = []) => `/${[election.slug, office.replaceAll("_", "-"), ...path.map((a) => a.slug)].join("/")}`;
export const lastPart = () => decodeURIComponent(location.pathname.split("/").filter(Boolean).at(-1) ?? "");
export const query = (values) => new URLSearchParams(Object.entries(values).filter(([, v]) => v)).toString();

/** What the browser tab says. */
export const titled = (page) => { document.title = t("site.title", { page }); };

/** Only follow links to web pages, never "javascript:" and the like. */
export const webLink = (url) => (/^https?:\/\//.test(url ?? "") ? url : null);

const menu = $(".menu");
menu?.addEventListener("click", (event) => { if (event.target.closest("a")) menu.open = false; });
document.addEventListener("keydown", (event) => { if (event.key === "Escape") for (const open of document.querySelectorAll(".menu[open], .drop details[open]")) open.open = false; });
document.addEventListener("pointerdown", (event) => {
  for (const open of document.querySelectorAll(".menu[open], .seat[open], .wide details[open]")) if (!open.contains(event.target)) open.open = false;
});

/** A dialog that shows a photo large, with zoom. The photo is fetched only when it is opened.
    Phone Back closes it and stays on the page, so nothing typed there is lost. */
export function openPhoto(url, label) {
  const image = h("img", { src: url, alt: label });
  const frame = h("div", { class: "photo-frame", tabindex: "0", role: "region", "aria-label": t("photo.move", { label }) }, image);
  let zoom = 1, looking, placed = [], pinch;
  // The part of the photo to keep in the middle. On a whole form that is the votes, at the right and above the middle.
  const start = () => (image.naturalHeight > image.naturalWidth ? [0.85, 0.36] : [0.5, 0.5]);
  const set = (next, [x, y] = looking ?? start(), at = [frame.clientWidth / 2, frame.clientHeight / 2]) => {
    zoom = Math.min(5, Math.max(1, next));
    looking = zoom === 1 ? null : [x, y];
    image.style.width = `${zoom * 100}%`;
    frame.scrollTo(x * image.offsetWidth - at[0], y * image.offsetHeight - at[1]);
    placed = [frame.scrollLeft, frame.scrollTop, frame.clientWidth];
  };
  /** Which part of the photo is at this place in the frame. */
  const part = ([x, y]) => [(frame.scrollLeft + x) / image.offsetWidth, (frame.scrollTop + y) / image.offsetHeight];
  const middle = () => part([frame.clientWidth / 2, frame.clientHeight / 2]);
  const inFrame = (x, y) => { const edge = frame.getBoundingClientRect(); return [x - edge.left, y - edge.top]; };
  const fingers = ([a, b]) => ({ apart: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY), at: inFrame((a.clientX + b.clientX) / 2, (a.clientY + b.clientY) / 2) });
  frame.addEventListener("scroll", () => { // moved by a finger, not by set() or by turning the phone
    if (zoom > 1 && frame.clientWidth === placed[2] && (frame.scrollLeft !== placed[0] || frame.scrollTop !== placed[1])) looking = middle();
  });
  image.addEventListener("load", () => { if (zoom > 1) set(zoom, start()); }); // "Bigger" was pressed before the photo came
  image.addEventListener("click", (event) => { if (zoom === 1) set(2.5, part(inFrame(event.clientX, event.clientY))); });
  frame.addEventListener("touchstart", (event) => {
    if (event.touches.length !== 2) return;
    const { apart, at } = fingers(event.touches);
    pinch = { apart, zoom, part: part(at) };
  }, { passive: true });
  frame.addEventListener("touchmove", (event) => {
    if (!pinch || event.touches.length !== 2) return;
    if (event.cancelable) event.preventDefault();
    const { apart, at } = fingers(event.touches);
    set(pinch.zoom * apart / pinch.apart, pinch.part, at);
    if (zoom > 1) looking = middle();
  }, { passive: false });
  frame.addEventListener("touchend", () => { pinch = null; });
  image.addEventListener("error", () => frame.replaceChildren(
    message(t("photo.failed"), "bad"), h("p", {}, h("a", { class: "button", href: url, target: "_blank", rel: "noopener" }, t("photo.new_page")))));
  const dialog = h("dialog", { class: "photo", "aria-label": label },
    h("div", { class: "photo-bar" },
      h("button", { type: "button", onclick: () => dialog.close() }, t("button.close")),
      h("button", { type: "button", onclick: () => set(zoom - 0.75) }, t("photo.smaller")),
      h("button", { type: "button", onclick: () => set(zoom + 0.75) }, t("photo.bigger"))),
    frame);
  const turned = new ResizeObserver(() => { if (zoom > 1) set(zoom); });
  const back = () => dialog.close();
  dialog.addEventListener("close", () => {
    turned.disconnect();
    removeEventListener("popstate", back);
    if (history.state?.photo) history.back();
    dialog.remove();
  });
  document.body.append(dialog);
  dialog.showModal();
  turned.observe(frame);
  history.pushState({ photo: true }, "");
  addEventListener("popstate", back);
}
