// "Tell me when help is needed": messages on this phone, asked for by a tap and switched off here.
import { api, h, message, show, t } from "./common.js";
import { store } from "./store.js";

const AFTER = 3; // answers before we offer it
const NONE = "00:00"; // the same time twice means no quiet hours
const HOME_SCREEN_FIRST = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const can = () => "PushManager" in globalThis && "Notification" in globalThis && "serviceWorker" in navigator;
let key;

/** The server's public key, asked for once. Null when messages are not set up. */
function publicKey() {
  key = key ?? api("/notifications/key").then((reply) => reply.public_key, () => { key = undefined; return null; });
  return key;
}

/** One short line after a few answers, and never on arrival. */
export function inviteOffer(sent) {
  const box = h("div");
  if (!store.get("invite") && sent >= AFTER && (can() || HOME_SCREEN_FIRST)) offer(box);
  return box;
}

/** On the first screen, only for people who already turned messages on. */
export function inviteSettings() {
  const box = h("div");
  if (store.get("invite")) isOn(box);
  return box;
}

const line = (box, text) => h("button", { type: "button", class: "plain", onclick: () => ask(box) }, t(text));

async function offer(box, note) {
  if (await publicKey()) show(box, note && message(note), line(box, "invite.offer"));
}

const isOn = (box) => show(box, line(box, "invite.is_on"));

function ask(box) {
  const old = store.get("invite");
  const perDay = h("select", { id: "i-day" }, [1, 2, 3, 4].map((n) => h("option", { value: n }, n)));
  perDay.value = old?.per_day ?? 2;
  const quiet = old && old.quiet_from !== old.quiet_to;
  const from = h("input", { id: "i-from", type: "time", value: quiet ? old.quiet_from : null });
  const to = h("input", { id: "i-to", type: "time", value: quiet ? old.quiet_to : null });
  const nights = h("input", { type: "checkbox", checked: old?.nights });
  const result = h("div", { "aria-live": "polite" });
  const go = h("button", { class: "main" }, t(old ? "invite.save" : "invite.turn_on"));
  const off = old && h("button", { type: "button", onclick: async () => {
    off.disabled = true;
    try {
      await api("/notifications", { method: "DELETE" });
    } catch (error) {
      if (error.status !== 401) { off.disabled = false; return show(result, message(error.message, "bad")); }
    }
    await stopMessages();
    dialog.close();
    show(box, message(t("invite.now_off")));
  } }, t("invite.turn_off"));
  const form = h("form", {}, h("p", {}, t("invite.about")),
    h("div", { class: "field" }, h("label", { for: "i-day" }, t("invite.per_day")), perDay),
    h("details", {}, h("summary", {}, t("invite.hours")),
      h("label", { class: "choice" }, nights, t("invite.nights")),
      h("fieldset", {}, h("legend", { class: "label" }, t("invite.quiet")), h("div", { class: "times" },
        h("div", {}, h("label", { for: "i-from" }, t("invite.from")), from), h("div", {}, h("label", { for: "i-to" }, t("invite.to")), to)))),
    result, h("div", { class: "actions" }, go, off, h("button", { type: "button", onclick: () => dialog.close() }, t("button.cancel"))));
  const dialog = h("dialog", { "aria-labelledby": "i-title" }, h("h2", { id: "i-title" }, t("invite.title")),
    can() ? form : [h("p", {}, t("invite.iphone")), h("button", { type: "button", class: "main", onclick: () => dialog.close() }, t("button.close"))]);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!from.value !== !to.value) return show(result, message(t("invite.both_times"), "bad"));
    const choices = { per_day: Number(perDay.value), quiet_from: from.value || NONE, quiet_to: to.value || NONE, nights: nights.checked };
    go.disabled = true;
    try {
      if (old) await api("/notifications", { method: "PATCH", body: choices });
      else await api("/notifications", { method: "POST", body: { ...choices, subscription: await subscribe() } });
      store.set("invite", choices);
      dialog.close();
      isOn(box);
    } catch (error) {
      if (old && [401, 404].includes(error.status)) { // the server dropped it, for example after a message could not arrive
        await stopMessages();
        dialog.close();
        return offer(box, t("invite.gone"));
      }
      go.disabled = false;
      show(result, message(error.message || t("invite.failed"), "bad"));
    }
  });
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}

/** Ask the browser for permission and an address for messages. Called only after a tap. */
async function subscribe() {
  const answer = await Notification.requestPermission();
  if (answer === "denied") throw new Error(t("invite.blocked"));
  const sayFailed = () => { throw new Error(t("invite.failed")); };
  if (answer !== "granted") sayFailed();
  const publicPoint = await publicKey();
  try {
    const worker = await navigator.serviceWorker.register("/web/sw.js");
    await active(worker);
    await (await worker.pushManager.getSubscription())?.unsubscribe(); // it may be for an older key
    const { endpoint, keys } = (await worker.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes(publicPoint) })).toJSON();
    return { endpoint, keys };
  } catch { return sayFailed(); }
}

/** `navigator.serviceWorker.ready` never settles here, because this page is outside the worker's folder. */
const active = (worker) => new Promise((done, fail) => {
  const starting = worker.installing ?? worker.waiting;
  if (worker.active || !starting) return done();
  starting.addEventListener("statechange", () => {
    if (starting.state === "activated") done();
    if (starting.state === "redundant") fail(new Error("the worker did not start"));
  });
});

const bytes = (text) => Uint8Array.from(atob(text.replaceAll("-", "+").replaceAll("_", "/")), (c) => c.charCodeAt(0));

/** Take the address back from the browser too, so nothing can reach this phone. */
export async function stopMessages() {
  store.drop("invite");
  try {
    const worker = await navigator.serviceWorker.getRegistration("/web/");
    await (await worker?.pushManager.getSubscription())?.unsubscribe();
  } catch { /* the server has already dropped it */ }
}
