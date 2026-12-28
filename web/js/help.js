import { botToken } from "./bot.js";
import { $, api, clockGap, h, message, openPhoto, show, t } from "./common.js";
import { askElection, nowReading } from "./election-name.js";
import { oneEntry, wholeEntry } from "./entries.js";
import { celebrate, friend, levels, shareAfter, sign, standing } from "./reward.js";
import { failed, fetched, rowPicture, toNumber } from "./row-picture.js";
import { keep, sendSaved, unsent } from "./sending.js";
import { hold, letGo, shown, still, typedTooSoon } from "./still.js";
import { readNotice, store } from "./store.js";
import { addText } from "./text.js";
import { whatIsWrong } from "./wrong-picture.js";
import HELP from "../text/en/help.js";

addText(HELP);

const work = $("#work"), saved = $("#saved"), count = () => store.get("sent", 0);
let struck = null; // said once, when staff took this person's name off the leaderboard
let task = null, entry = null, timer = 0, retry = 0, resume = null;
let leave = store.get("claim"); // the number this phone showed when the page was opened before
let round = 0; // goes up when this phone is forgotten, so that a reply on its way draws nothing
const known = askElection();

/** Keep what is typed, with its number: a phone short of memory may load this page again after WhatsApp was open. */
function typing(input) {
  if (!still()) return store.set("draft", { claim: task?.claim_id, typed: input.value });
  input.value = "";
  typedTooSoon();
}

// Sending ---------------------------------------------------------------------------------------------------

/** `mine` is the number on the screen when the button was made. */
async function answer(mine, body) {
  if (!mine || task !== mine || still()) return;
  finished();
  keep(mine.claim_id, body);
  await deliver();
}
function finished() {
  task = null;
  clearTimeout(timer);
  store.drop("draft");
}

async function deliver() {
  clearTimeout(retry);
  resume = null;
  if ($("form", work)) hold(); else wait("wait.sending");
  const now = round, outcome = await sendSaved();
  if (now !== round) return;
  if (outcome === "sent") await next("", true);
  else if (typeof outcome === "string") await next(t(`help.${outcome}`));
  else waitForConnection(outcome);
}

function waitForConnection(kept) {
  resume = deliver;
  screen(
    h("h1", { tabindex: "-1" }, t("help.kept")),
    message(kept.status === 0 ? t("help.kept_offline") : kept.message, "bad"),
    kept.status !== 0 && h("p", { class: "lead" }, t("help.kept_later")),
    h("p", { class: "actions" }, h("button", { type: "button", class: "main full", onclick: () => deliver() }, t("button.again"))));
  retry = setTimeout(() => deliver(), Math.max(15, kept.retryAfter) * 1000);
}
globalThis.visualViewport?.addEventListener("resize", () => { // the keyboard opened: the number first, then its box
  if (document.activeElement?.id === "answer") $(".close-up, .message.bad", work)?.scrollIntoView();
});
addEventListener("online", () => resume?.());

// Screens ---------------------------------------------------------------------------------------------------

function screen(...content) {
  letGo();
  entry = null;
  show(saved);
  show(work, h("div", { class: "stack" }, content));
  $("h1", work)?.focus();
  scrollTo(0, 0);
}
/** Said at the top, also to a person who has moved down the page. */
function say(what) {
  show(saved, what);
  saved.scrollIntoView({ block: "nearest" });
}
const wait = (text) => show(work, h("p", { class: "wait", role: "status" }, t(text)));

/** Get the next number and show it once its photo is here. `thanks`: an answer was saved a moment ago. */
async function next(note = "", thanks = false) {
  if ($("form", work)) hold(); else wait("wait.number");
  resume = null;
  const now = round;
  let why, found, photo;
  const ask = { method: "POST", body: { leave }, nothing: (reason) => { why = reason; } };
  try {
    if (!store.get("helping", false)) await join();
    try { found = await api("/tasks/next", ask); }
    catch (error) {
      if (error.status !== 401) throw error; // this phone is not known any more: start again, once
      await join();
      found = await api("/tasks/next", ask);
    }
    if (found) [photo] = await Promise.all([fetched(found.close_up_url ?? found.whole_form_url), known]);
  } catch (error) {
    if (now !== round) return;
    if (error.status === 0) resume = next;
    screen(
      h("h1", { tabindex: "-1" }, t(error.code?.startsWith("bot_check") ? "bot.failed_title" : "help.not_now")),
      message(error.message, "bad"),
      h("p", { class: "actions" }, h("button", { type: "button", class: "main full", onclick: () => next() }, t("button.again"))));
    return thanks && celebrate(count());
  }
  if (now !== round) return;
  leave = undefined;
  if (found) {
    const removed = readNotice(found);
    draw(found, photo, [struck && t(struck), removed && t(removed)].filter(Boolean).join(" "), thanks);
    struck = null;
  } else screen(
    h("h1", { tabindex: "-1" }, t("help.none")),
    h("p", {}, t(why === "answered-nearby" ? "help.none_nearby" : "help.none_about")),
    h("p", { class: "actions" }, h("button", { type: "button", class: "main", onclick: () => next() }, t("button.again")), h("a", { class: "button", href: "/" }, t("help.results"))),
    count() > 0 && shareAfter(count(), thanks));
  below(thanks);
  if (thanks) celebrate(count());
  else if (note) sign(6000, note);
  $("#said").textContent = thanks ? t("help.saved_next") : note;
}

/** Under the number, away from the buttons: messages, and every level. */
function below(thanks) {
  const n = count(), open = $("#levels details")?.open, all = n > 0 && levels(n);
  if (all && open) all.open = true;
  show($("#levels"), all);
  const now = round; // no offer on arrival
  if (!$("#invites button") && (thanks || store.get("invite"))) import("./invite.js").then((m) => now === round && show($("#invites"), store.get("invite") ? m.inviteSettings() : m.inviteOffer(n)), () => {});
}

async function join() {
  const token = await botToken(() => {
    const box = h("div", { class: "bot-check" });
    screen(...invitation(), h("p", {}, t("bot.about")), box);
    $("button", work).disabled = true;
    return box;
  });
  struck = readNotice(await api("/helpers", { method: "POST", body: { bot_check: token } }));
  store.set("helping", true);
}

/** Give this number back: skip it, or say that its picture is wrong. When that fails, the number and what was typed stay. */
async function giveBack(mine, how, body, failed, note) {
  hold();
  try {
    await api(`/claims/${encodeURIComponent(mine.claim_id)}/${how}`, { method: "POST", body });
  } catch (error) {
    if (error.status !== 409) { // 409: it was already passed on
      letGo();
      return failed(message(error.message, "bad"));
    }
  }
  if (task !== mine) return; // time ran out while we waited
  finished();
  await next(note);
}

/** When the number cannot be read, or the picture is wrong. */
function cannotRead(mine, whole) {
  return h("details", {}, h("summary", {}, t("help.cannot")), h("div", { class: "stack" },
    h("div", { class: "actions" }, !whole && h("button", { type: "button", onclick: () => answer(mine, { mark: "unreadable", as_written: "" }) }, t("help.unreadable")),
      h("button", { type: "button", onclick: () => giveBack(mine, "skip", undefined, say) }, t("help.skip"))),
    whatIsWrong(mine, (problem, failed) => giveBack(mine, "flag", { problem }, failed, t("help.wrong_thanks"))),
    h("button", { type: "button", class: "plain", onclick: () => openPhoto(mine.whole_form_url, t("help.whole_photo")) }, t("help.see_form"))));
}

function expired() {
  task = null;
  document.querySelectorAll("dialog[open]").forEach((d) => d.close());
  screen(
    h("h1", { tabindex: "-1" }, t("help.expired")),
    h("p", {}, t("help.expired_about")),
    h("p", { class: "actions" }, h("button", { type: "button", class: "main full", onclick: () => next() }, t("help.next"))));
}

/** Everything changes in one step. The box itself stays, so that the keyboard does. */
function draw(mine, image, notice, thanks) {
  const n = count(), whole = mine.kind === "whole_form" || !mine.close_up_url, words = mine.kind !== "number", another = Boolean($("form", work));
  const label = whole ? t("help.whole_photo") : mine.row_label ? t("help.close_up_of", { row: mine.row_label }) : t("help.close_up"), src = mine.close_up_url ?? mine.whole_form_url;
  if (image) image.alt = label;
  const old = !whole && entry?.words === words ? entry : null, typed = old && document.activeElement === old.input;
  if (!old) screen();
  else show(saved);
  task = mine;
  nowReading(mine.election);
  store.set("claim", mine.claim_id);
  const draft = store.get("draft"), now = whole ? null : old ?? oneEntry(words, (body) => answer(task, body), typing);
  const form = whole ? wholeEntry(mine.fields, (body) => answer(mine, body)) : now.form, stack = $(".stack", work);
  if (old) [...stack.children].forEach((part) => part !== form && part.remove());
  else stack.append(form);
  form.before(...[notice && message(notice), friend(), standing(n), h("h1", { tabindex: "-1" }, t(whole ? "help.whole" : words ? "help.title_detail" : "help.title")),
    mine.election && h("p", { class: "from" }, mine.election.name),
    mine.row_label && h("p", { class: "row-label" }, mine.row_label),
    !whole && !words ? rowPicture(mine, label, image)
      : image ? h("button", { type: "button", class: whole ? "close-up tall" : "close-up box", onclick: () => openPhoto(src, label) }, image) : failed()].flat().filter(Boolean));
  form.after(...[n > 0 && shareAfter(n, thanks), cannotRead(mine, whole)].filter(Boolean));
  entry = now;
  now?.renew(draft?.claim === mine.claim_id ? draft.typed : "");
  if (another) image?.classList.add("new"); // two numbers can look alike: people must see that this is the next one
  if ($(".slide", work)) toNumber($(".slide", work));
  const keyboard = typed && matchMedia("(pointer: coarse)").matches;
  $(typed || matchMedia("(pointer: fine)").matches ? "input" : "h1", work).focus({ preventScroll: true }); // else a phone's keyboard would hide the photo
  if (keyboard) $(".close-up, .message.bad", work)?.scrollIntoView(); else scrollTo(0, 0);
  shown();
  const left = new Date(mine.expires_at) - Date.now() - clockGap();
  clearTimeout(timer);
  if (left > 0) timer = setTimeout(expired, left);
}

// Start -----------------------------------------------------------------------------------------------------

const invitation = () => [friend(), h("h1", { tabindex: "-1" }, t("help.title")), h("p", {}, t("help.about")),
  h("button", { type: "button", class: "main full", onclick: () => next() }, t("help.start"))];

/** People start straight on the first number. Only when a bot check comes first is there something to press. */
async function begin() {
  if (store.get("draft")?.typed && store.get("draft").claim === leave) leave = undefined; // half typed: they go on with that number
  if (unsent().length) return deliver();
  wait("wait.number");
  const check = !store.get("helping", false) && await api("/helpers/bot-check").catch(() => null);
  await known;
  if (check && check.site_key) screen(...invitation());
  else await next();
}

$("#forget").disabled = false;
$("#forget").onclick = async () => {
  const phone = await import("./forget.js").catch(() => null);
  if (!phone) return say(message(t("error.offline"), "bad"));
  const found = await phone.forgetName(unsent().length, say);
  if (found === null) return;
  round += 1;
  leave = resume = undefined;
  finished();
  clearTimeout(retry);
  await phone.clear();
  for (const part of ["#invites", "#levels"]) show($(part));
  screen(message([t("help.forgotten"), !found && t("help.name_stays")].filter(Boolean).join(" ")), ...invitation());
};
begin();
