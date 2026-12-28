// The thanks after an answer. It is the same for every answer, so it never hints whether an answer matched others or was
// a test. Points and levels come only from how many answers this phone sent. They stay on the phone and give no extra say.
import { bar, h, num, svg, t } from "./common.js";
import { tallied } from "./election-name.js";
import { sharing } from "./share.js";
import { started } from "./shared.js";
import { store } from "./store.js";

const NEEDED = Array.from({ length: 51 }, (_, level) => Math.round(level ** 1.9)); // answers for each level: fast at first
export const MEDALS = ["#c98450", "#c3c8cc", "#f0c02e", "#99c335", "#ff9a8f", "#9fdcf2"]; // one for every ten levels
export const medalOf = (level) => Math.floor(level / 10);
const isUp = (n) => levelOf(n) > levelOf(n - 1);
const isBig = (n) => isUp(n) && (levelOf(n) === 1 || levelOf(n) % 10 === 0); // a new name
const points = (n) => t("reward.points", { text: num(n * 10) });
export const levelOf = (n) => NEEDED.findLastIndex((x) => x <= n);

/** One quiet line above a number. */
export const standing = (n) => n > 0 && h("p", { class: "standing" }, t("reward.standing", { level: levelOf(n), points: points(n) }));

const day = () => new Date().toDateString();
const today = () => (store.get("today")?.day === day() ? store.get("today").n : 0);
/** Count one more number that this phone has sent. */
export function countOne() {
  store.set("sent", store.get("sent", 0) + 1);
  if (store.get("sent") === 1) started();
  store.set("today", { day: day(), n: today() + 1 });
}

/** For someone who came by a friend's link: what this is, until the first answer. Only whole numbers in the link are shown. */
export function friend() {
  if (store.get("sent", 0)) return false;
  const link = new URLSearchParams(location.search);
  const whole = (name, most) => { const n = /^[1-9]\d{0,5}$/.test(link.get(name) ?? "") ? Number(link.get(name)) : 0; return n <= most ? n : 0; };
  const level = whole("level", 50), read = whole("read", 100000);
  return level > 0 && h("p", { class: "friend" }, t(read > 1 ? "reward.friend_read" : "reward.friend", { n: level, read, votes: tallied() }));
}

/** What a picture of this level needs. */
export const levelLook = (level) => ({ n: level, name: t(`reward.name_${medalOf(level)}`), colour: MEDALS[medalOf(level)] });

const ONE_SMS = 160;
/** Ask a friend, with what this person did today. `named`: they have a new name, such as Silver, since a moment ago.
    Nothing here says where a form is from, whom it is for, or whether an answer was right. */
export function shareRow(title, named, picture) {
  return sharing(title, () => {
    const level = levelOf(store.get("sent", 0)), read = today(), few = read < 5;
    const say = (kind, values) => t(`share.${few ? "first" : named ? "name" : "did"}${kind}`, { n: level, read, name: t(`reward.name_${medalOf(level)}`), votes: tallied(), ...values });
    const link = `${location.origin}/help${few ? "?shared" : `?level=${level}&read=${read}`}`;
    const short = [say("_sms"), say("_brief"), say("_brief", { votes: t("tallied.any") })];
    return { link, long: say(""), short: short.find((x) => x.length + 1 + link.length <= ONE_SMS) ?? short[2] };
  }, picture && levelLook(levelOf(store.get("sent", 0))));
}
export const shareAfter = (n, justNow) => shareRow(justNow && isUp(n) ? t("reward.reached", { n: levelOf(n) }) : t("reward.share"), justNow && isBig(n), justNow && isUp(n));

/** The thanks after answer number `n`: a short sign that never takes a tap, and paper slips. The next number is already there. */
export function celebrate(n) {
  const level = levelOf(n), count = h("span", {}, points(n));
  const mark = sign(3000, !isUp(n) ? t("reward.thanks") : isBig(n) ? t("reward.level_name", { n: level, name: t(`reward.name_${medalOf(level)}`) }) : t("reward.level", { n: level }),
    " ", h("b", {}, t("reward.plus")), " ", !isUp(n) && count);
  import("./confetti.js").then((m) => m.confetti(isBig(n) ? "name" : isUp(n) ? "level" : "small", mark), () => {}); // fetched with the first thanks
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  let more = 0;
  const up = setInterval(() => {
    count.textContent = t("reward.points", { text: num((n - 1) * 10 + more) });
    if (more++ === 10) clearInterval(up);
  }, 60);
}
/** Words over the points for `lasts` milliseconds. When the points are scrolled away, for example by the keyboard, they are
    at the foot of the screen. */
export function sign(lasts, ...words) {
  document.querySelector(".sign")?.remove();
  const place = document.querySelector(".standing"), inSight = place && place.getBoundingClientRect().top >= 0;
  const mark = h("span", { class: inSight ? "sign" : "sign low", "aria-hidden": "true" }, words);
  (inSight ? place : document.body).append(mark);
  setTimeout(() => mark.remove(), lasts);
  return mark;
}

/** Every level and its name, for people who want to look. */
export function levels(n) {
  const level = levelOf(n), from = NEEDED[level], to = NEEDED[level + 1];
  return h("details", { class: "levels" }, h("summary", {}, t("reward.all")),
    to && bar(Math.max(n - from, (to - from) / 25), to - n), // a new level starts nearly empty
    h("p", {}, to ? t("reward.more", { n: (to - n) * 10, next: level + 1 }) : t("reward.top")),
    h("ul", {}, MEDALS.map((_, i) => h("li", {},
      disc(i * 10, i > medalOf(level)), h(i <= medalOf(level) ? "b" : "span", {}, t(`reward.name_${i}`)),
      h("span", { class: "soft" }, i === 5 ? t("reward.last_level") : t("reward.levels", { from: i * 10 || 1, to: i * 10 + 9 }))))));
}
function words(tag, text) {
  tag.textContent = text;
  return tag;
}

/** A small medal in the colour of a level, with the level in it when `named`. */
export function disc(level, empty, named) {
  return svg("svg", { class: "disc", viewBox: "0 0 30 30", ...(named ? { role: "img", "aria-label": t("reward.level_short", { n: level }) } : { "aria-hidden": "true" }) },
    svg("circle", { cx: 15, cy: 15, r: 13, fill: empty ? "none" : MEDALS[medalOf(level)] }),
    ...(named ? [words(svg("text", { x: 15, y: 20, "text-anchor": "middle" }), level)] : []));
}
