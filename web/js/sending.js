// Answers on their way to the server. Each is saved on this phone first, with the number it was typed for.
import { api, ApiError, newKey } from "./common.js";
import { countOne } from "./reward.js";
import { openedHelp } from "./shared.js";
import { store } from "./store.js";

export const unsent = () => store.get("unsent", []);
export const keep = (claim, answer) => store.set("unsent", [...unsent(), { claim, key: newKey(), answer }]);
let sending = null;
openedHelp(); // only Help loads this file

/** Send every saved answer, oldest first. An answer leaves the phone's list only once the server has replied.
    Returns "sent", "late" (someone else has that number now), "refused", or the error when there is no connection yet. */
export function sendSaved() {
  sending = sending ?? sendAll().finally(() => { sending = null; });
  return sending;
}
async function sendAll() {
  let outcome = "sent";
  for (const item of unsent()) {
    try {
      await api(`/claims/${encodeURIComponent(item.claim)}/answer`, { method: "POST", key: item.key, body: item.answer });
      if (unsent().some((x) => x.key === item.key)) countOne(); // not when this phone was forgotten meanwhile
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (error.status === 0 || error.status === 429 || error.status >= 500) return error;
      outcome = error.status === 409 ? "late" : "refused";
    }
    store.set("unsent", unsent().filter((x) => x.key !== item.key));
  }
  return outcome;
}
