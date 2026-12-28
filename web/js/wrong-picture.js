// "Report a mistake": something is wrong with the picture, not with the number. People tell us instead of guessing.
import { h, show, t } from "./common.js";

const PROBLEMS = ["wrong_row", "bad_close_up", "wrong_station", "wrong_form", "bad_photo"];
/** What can be wrong here. A number has no label, so nobody can say that it is from the wrong row. */
const possible = (task) => PROBLEMS.filter((name) => (name === "wrong_row" ? task.row_label : name !== "bad_close_up" || task.close_up_url));

/** `send` gets the problem, and a function that shows why it could not be sent. */
export function whatIsWrong(task, send) {
  const result = h("div", { "aria-live": "polite" });
  const form = h("form", { class: "stack" }, h("fieldset", { class: "choices" }, h("legend", { class: "hide-text" }, t("help.wrong")),
    possible(task).map((name) => h("label", { class: "choice" }, h("input", { type: "radio", name: "problem", value: name, required: true }), t(`help.${name}`)))),
    result, h("button", {}, t("button.send")));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    send(new FormData(form).get("problem"), (what) => show(result, what));
  });
  return h("details", {}, h("summary", {}, t("help.wrong")), form);
}
