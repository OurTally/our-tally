// The volunteer leaderboard. Only people who chose a name are on it.
import HELP from "../text/en/help.js";
import { $, api, h, load, message, num, show, t } from "./common.js";
import { askElection } from "./election-name.js";
import { disc, levelOf, shareRow } from "./reward.js";
import { readNotice, store } from "./store.js";
import { addText } from "./text.js";

addText(HELP);
const box = $("#leaders");

function row(x, mine) {
  const words = [h("span", { class: "nth" }, num(x.place)), disc(x.level, false, true), h("span", { class: "who" }, mine ? t("leaders.you", { name: x.name }) : x.name), h("b", {}, num(x.count))];
  if (mine) return h("li", { class: "mine" }, h("div", { class: "leader" }, words));
  const answer = h("div", { "aria-live": "polite" });
  const report = h("button", { type: "button", class: "plain", onclick: async () => {
    report.disabled = true;
    try {
      await api(`/leaders/${encodeURIComponent(x.id)}/report`, { method: "POST" });
      report.remove();
      show(answer, t("leaders.reported"));
    } catch (error) {
      report.disabled = false;
      show(answer, message(error.message, "bad"));
    }
  } }, t("leaders.report"));
  return h("li", {}, h("details", {}, h("summary", { class: "leader" }, words), report, answer));
}

function nameForm(change) {
  const input = h("input", { id: "name", type: "text", maxlength: "20", autocomplete: "off", required: true, "aria-describedby": "name-problem" });
  const problem = h("div", { id: "name-problem", "aria-live": "polite" }), send = h("button", { class: "main full" }, t("leaders.show"));
  const form = h("form", { class: "stack", novalidate: true }, h("div", {}, h("label", { for: "name" }, t("leaders.name")), input), problem, send);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const name = input.value.trim().replace(/\s+/g, " ");
    if (name.length < 2) return show(problem, message(t("error.name_not_valid"), "bad"));
    send.disabled = true;
    try {
      await api("/helpers/me/name", { method: "PUT", body: { name } });
      await load(box, draw);
      $("h1", box)?.focus({ preventScroll: true });
      $(".mine", box)?.scrollIntoView({ block: "center" });
    } catch (error) {
      send.disabled = false;
      show(problem, message(error.message, "bad"));
      input.focus();
    }
  });
  return h("div", {}, !change && h("h2", {}, t("leaders.join")), h("p", {}, t("leaders.join_about")), form);
}

function yours(board) {
  if (board.you) {
    const result = h("div", { "aria-live": "polite" });
    const leave = async () => {
      try { await api("/helpers/me/name", { method: "DELETE" }); await load(box, draw); }
      catch (error) { show(result, message(error.message, "bad")); }
    };
    return h("div", {}, 
      board.can_choose_name && h("details", {}, h("summary", {}, t("leaders.change")), nameForm(true)),
      h("button", { type: "button", class: "plain", onclick: leave }, t("leaders.leave")), result);
  }
  if (!board.can_choose_name) return h("p", {}, t("leaders.no_more"));
  return store.get("sent", 0) ? nameForm(false)
    : h("div", {}, h("p", {}, t("leaders.start_first")), h("a", { class: "button main full", href: "/help" }, t("menu.help")));
}

/** The names to show. The server counts once an hour; this phone knows its own number now, and stands where that puts it. */
function rows(board, sent) {
  const others = board.top.filter((x) => x.id !== board.you?.id && x.count > 0), count = Math.max(board.you?.count ?? 0, sent);
  if (!board.you || !count) return others.map((x, i) => row({ ...x, place: i + 1 }));
  const ahead = others.filter((x) => x.count > count || (x.count === count && x.place < board.you.place)).length;
  const far = ahead === others.length && board.top.length > 9; // below the names we know: the place of the last count
  const mine = row({ ...board.you, count, level: levelOf(count), place: far ? Math.max(ahead + 1, board.you.place) : ahead + 1 }, true);
  const list = others.map((x, i) => row({ ...x, place: i < ahead ? i + 1 : i + 2 }));
  list.splice(ahead, 0, mine);
  return ahead < 10 ? list.slice(0, 10) : list;
}

async function draw() {
  const board = await api("/leaders"), notice = readNotice(board), sent = store.get("sent", 0), list = rows(board, sent), others = list.some((x) => !x.classList.contains("mine")), week = board.numbers_read.this_week;
  show(box, h("div", { class: "sides" }, h("div", {}, notice && message(t(notice)), h("h1", { tabindex: "-1" }, t("leaders.title")),
    week > 0 && h("p", {}, t("leaders.week", { n: week, text: num(week) })),
    list.length > 0 && [h("p", { class: "soft leaders-head" }, t("leaders.about")), h("ol", { class: "leaders" }, list)],
    h("p", { class: "soft" }, t(others ? "leaders.wait" : board.you ? "leaders.alone" : "leaders.empty"))),
    h("div", { class: "beside panel" }, yours(board), sent > 0 && shareRow(t("reward.share"), false, true))));
}
askElection();
load(box, draw);
