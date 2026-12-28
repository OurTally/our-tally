// "Forget this phone": the server forgets the name, and this phone everything it kept. Loaded when somebody asks for it.
import { api, message, t } from "./common.js";
import { stopMessages } from "./invite.js";
import { store } from "./store.js";

/** False when the server did not know this phone, so it cannot find the name either. Null when nothing was forgotten. */
export async function forgetName(waiting, say) {
  if (!confirm([t("help.forget_sure"), waiting && t("help.forget_unsent", { n: waiting })].filter(Boolean).join(" "))) return null;
  try {
    await api("/helpers/me", { method: "DELETE" });
  } catch (error) {
    if (error.status === 401) return false;
    say(message(error.message, "bad"));
    return null;
  }
  return true;
}

export async function clear() {
  for (const name of ["helping", "sent", "unsent", "today", "claim", "shared"]) store.drop(name);
  await stopMessages();
}
