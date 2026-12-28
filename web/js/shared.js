// How many people a shared link brings: only a total for each day and kind of link. What this phone remembers stays on it,
// and nothing says who sent the link. Counting never holds up the page, and a failure is not shown.
import { clockGap, params } from "./common.js";
import { store } from "./store.js";

// Without cookies: the server is not told whose phone it is.
const send = (kind, step) => fetch("/shared", { method: "POST", credentials: "omit", keepalive: true,
  headers: { "Content-Type": "application/json" }, body: JSON.stringify({ kind, step }) }).catch(() => {});

/** Someone opened this page. `kind` is level, results or plain; a page that nobody shared counts nothing. */
export function opened(kind) {
  const day = new Date(Date.now() + clockGap() + 3 * 3600000).toISOString().slice(0, 10);
  if (!(params().has("shared") || kind === "level") || store.get("shared")?.day === day) return;
  store.set("shared", { day, kind });
  send(kind, "opened");
}

/** Help, opened by a link with a level or without one. */
export const openedHelp = () => opened(/^([1-9]|[1-4]\d|50)$/.test(params().get("level") ?? "") ? "level" : "plain");

/** This phone has just sent its first number. */
export function started() {
  const from = store.get("shared");
  if (from && !from.started) {
    store.set("shared", { ...from, started: true });
    send(from.kind, "started");
  }
}
