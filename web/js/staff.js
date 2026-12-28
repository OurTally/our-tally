// Sign-in and own sessions, shared by the reviewer and admin pages.
import STAFF from "../text/en/staff.js";
import { api, ApiError, h, load, message, moment, show, t } from "./common.js";
import { addText } from "./text.js";

addText(STAFF);

const canUsePasskeys = () => Boolean(globalThis.PublicKeyCredential?.parseRequestOptionsFromJSON);

async function signIn() {
  const options = await api("/staff/session/options", { method: "POST" });
  const credential = await navigator.credentials.get({ publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(options) });
  await api("/staff/session", { method: "POST", body: { credential: credential.toJSON() } });
}

async function acceptInvite(invite) {
  const options = await api("/staff/passkey/options", { method: "POST", body: { invite } });
  const credential = await navigator.credentials.create({ publicKey: PublicKeyCredential.parseCreationOptionsFromJSON(options) });
  await api("/staff/passkey", { method: "POST", body: { invite, credential: credential.toJSON() } });
}

/** Show the sign-in screen in `box`, then call `ready`. An invite link has its code after the # sign. */
function signInScreen(box, title, ready) {
  const invite = new URLSearchParams(location.hash.slice(1)).get("invite");
  const result = h("div", { "aria-live": "polite" });
  const button = h("button", { type: "button", class: "main big", onclick: async () => {
    button.disabled = true;
    try {
      await (invite ? acceptInvite(invite) : signIn());
      history.replaceState(null, "", location.pathname);
      await load(box, ready);
    } catch (error) {
      button.disabled = false;
      if (!(error instanceof ApiError || error instanceof DOMException)) console.error(error);
      show(result, message(error instanceof ApiError ? error.message : t("staff.passkey_failed"), "bad"));
    }
  } }, t(invite ? "staff.make_passkey" : "staff.sign_in"));
  show(box,
    h("h1", {}, title),
    h("p", { class: "lead" }, t(invite ? "staff.invited" : "staff.who")),
    canUsePasskeys() ? h("p", { class: "actions" }, button) : message(t("staff.too_old"), "bad"),
    result,
    !invite && h("p", {}, h("a", { href: "/help" }, t("staff.help"))));
}

/** Run `work`. If nobody is signed in, or the sign-in has ended, show the sign-in screen and run it after that. */
export async function asStaff(box, title, work) {
  if (location.hash.startsWith("#invite=")) return signInScreen(box, title, work);
  try {
    await work();
  } catch (error) {
    if (error.status !== 401) throw error;
    signInScreen(box, title, work);
  }
}

/** Why saving failed. If the sign-in has ended, sign in here and save again: nothing typed is lost. */
export function saveError(error, form) {
  const failed = message(error.message, "bad");
  if (error.status !== 401 || !canUsePasskeys()) return failed;
  const button = h("button", { type: "button", onclick: async () => {
    button.disabled = true;
    try {
      await signIn();
      form.requestSubmit();
    } catch { failed.textContent = t("staff.passkey_failed"); }
    button.disabled = false;
  } }, t("staff.sign_in"));
  return [failed, h("p", {}, button)];
}

export const namesLink = () => h("p", {}, h("a", { class: "tap", href: "/names" }, t("names.title")));

/** The person's own open sessions, each with a button to end it. */
export async function mySessions(box) {
  const { sessions } = await api("/staff/sessions");
  const result = h("div", { "aria-live": "polite" });
  const end = async (path, here) => {
    try {
      await api(path, { method: "DELETE" });
      if (here) location.reload(); else await mySessions(box);
    } catch (error) { show(result, message(error.message, "bad")); }
  };
  show(box, h("ul", { class: "rows" }, sessions.map((s) => h("li", { class: "block" },
    h("p", {}, h("b", {}, s.this_one ? t("staff.this_one", { device: s.device }) : s.device)),
    h("p", { class: "soft small" }, t("staff.seen", { started: moment(s.started_at), seen: moment(s.last_seen_at) })),
    h("button", { type: "button", onclick: () => end(`/staff/sessions/${encodeURIComponent(s.id)}`, s.this_one) }, t(s.this_one ? "staff.sign_out" : "staff.end"))))),
    result,
    sessions.length > 1 && h("p", {}, h("button", { type: "button", onclick: () => confirm(t("staff.everywhere_sure")) && end("/staff/sessions", true) }, t("staff.everywhere"))));
}
export const mySessionsPart = () => {
  const box = h("div");
  const part = h("details", {}, h("summary", {}, t("staff.sessions")), box);
  part.addEventListener("toggle", () => part.open && load(box, () => mySessions(box)));
  return part;
};

/** Ask for a written reason before a change. `work(reason)` makes the change; its error is shown here. */
export function askReason(title, text, action, work, shortest = 5) {
  const reason = h("textarea", { id: "why", rows: "3", minlength: String(shortest), maxlength: "500", required: true });
  const result = h("div", { "aria-live": "polite" });
  const go = h("button", { class: "main" }, action);
  const form = h("form", {}, h("p", {}, text),
    h("div", { class: "field" }, h("label", { for: "why" }, t("staff.why")), reason), result,
    h("div", { class: "actions" }, go, h("button", { type: "button", onclick: () => dialog.close() }, t("button.cancel"))));
  const dialog = h("dialog", { "aria-labelledby": "why-title" }, h("h2", { id: "why-title" }, title), form);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    go.disabled = true;
    try {
      await work(reason.value.trim());
      dialog.close();
    } catch (error) {
      go.disabled = false;
      if (!(error instanceof ApiError)) console.error(error);
      show(result, saveError(error, form));
    }
  });
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}
