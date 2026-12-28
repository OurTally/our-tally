// Where people type what they see.
import { h, message, show, t } from "./common.js";

/** One box for a number, or for words when `words`. `answer` gets what the person typed, or that there is nothing to type:
    an empty box, a dash or a line drawn through. Blank is never zero, so that button is always in sight.
    The same box serves the next number, so that a phone's keyboard stays open: `renew` empties it. */
export function oneEntry(words, answer, typing) {
  const input = h("input", { id: "answer", type: "text", "aria-label": words ? null : t("help.type_number"), inputmode: words ? null : "numeric", autocomplete: "off", maxlength: words ? 100 : 12,
    class: words ? "answer longer" : "answer", "aria-describedby": "answer-problem" });
  const problem = h("div", { id: "answer-problem", "aria-live": "polite" });
  const keepFocus = (event) => event.preventDefault(); // a tap on a button would close the keyboard
  const form = h("form", { class: "stack", novalidate: true }, h("div", {}, h("label", { for: "answer" }, t(words ? "help.type_detail" : "help.empty_hint")), input), problem,
    h("div", { class: "send" }, h("button", { class: "main", onmousedown: keepFocus }, t("button.send")),
      h("button", { type: "button", onmousedown: keepFocus, onclick: () => (input.value.trim() ? say("clear_first") : answer({ mark: "blank", as_written: "" })) }, t(words ? "help.no_words" : "help.blank"))));
  const say = (what) => {
    show(problem, message(t(`help.${what}`), "bad"));
    input.focus();
  };
  input.addEventListener("input", () => typing(input));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const typed = words ? input.value.trim() : input.value.replace(/[\s\-_–—]/g, "");
    const wrong = words ? !typed && "words_first" : !/^\d{1,12}$/.test(typed) && "digits_only";
    if (!wrong) return answer({ mark: "written", as_written: typed });
    say(wrong);
  });
  const renew = (typed) => { input.value = typed; show(problem); };
  return { words, form, input, renew };
}

/** Rows of boxes in the order of the paper. The totals get their own heading, so nobody takes them for candidates. */
export function underHeadings(rows, draw) {
  if (rows.length < 2) return rows.map(draw);
  const isVote = (row) => row.field.startsWith("candidate_");
  return rows.map((row, i) => [(i === 0 || isVote(row) !== isVote(rows[i - 1])) && h("h2", {}, t(isVote(row) ? "field.votes_title" : "field.totals_title")), draw(row)]);
}

/** A box for every number on the form. */
export function wholeEntry(fields, answer) {
  const rows = fields.map(({ field, label }) => {
    const input = h("input", { id: `f-${field}`, inputmode: "numeric", autocomplete: "off", maxlength: "9" });
    const kind = h("select", { "aria-label": t("help.whole_box", { name: label }) },
      ["written", "blank", "unreadable"].map((mark) => h("option", { value: mark }, t(`help.${mark}`))));
    kind.addEventListener("change", () => { input.disabled = kind.value !== "written"; if (input.disabled) input.value = ""; });
    return { field, label, input, kind };
  });
  const problem = h("div");
  const form = h("form", { novalidate: true },
    h("p", {}, t("help.whole_about")),
    underHeadings(rows, (r) => h("div", { class: "entry" }, h("label", { for: `f-${r.field}` }, r.label), r.input, r.kind)),
    h("div", { class: "actions" }, h("button", { class: "main full" }, t("help.whole_send"))));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const wrong = rows.find((r) => r.kind.value === "written" && !/^\d+$/.test(r.input.value.trim()));
    if (wrong) {
      show(problem, message(t("help.whole_missing", { name: wrong.label }), "bad"));
      wrong.kind.after(problem);
      return wrong.input.focus();
    }
    answer({ fields: Object.fromEntries(rows.map((r) => [r.field, { mark: r.kind.value, as_written: r.input.value.trim() }])) });
  });
  return form;
}
