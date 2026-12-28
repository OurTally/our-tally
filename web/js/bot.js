// Cloudflare's bot check, for people who start helping. It is the only outside script on the site, and the server
// lets it load on /help only, and only when a site key is set.
import { api, ApiError, t } from "./common.js";

const SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
const LOAD_FOR = 20000; // milliseconds
const failed = (text) => new ApiError(403, "bot_check_failed", t(text));
let loading;

function loadScript() {
  loading = loading ?? new Promise((done, fail) => {
    const script = document.createElement("script");
    const giveUp = () => { script.remove(); loading = null; fail(failed("bot.load_failed")); };
    const timer = setTimeout(giveUp, LOAD_FOR);
    script.onload = () => { clearTimeout(timer); if (globalThis.turnstile) done(); else giveUp(); };
    script.onerror = () => { clearTimeout(timer); giveUp(); };
    script.src = SCRIPT;
    document.head.append(script);
  });
  return loading;
}

/** The token for POST /helpers, or "" when there is no check. `makeRoom` shows the screen for it and returns its box. */
export async function botToken(makeRoom) {
  const { site_key: sitekey } = await api("/helpers/bot-check");
  if (!sitekey) return "";
  const box = makeRoom();
  await loadScript();
  return new Promise((done, fail) => {
    const stop = () => { fail(failed("error.bot_check_failed")); return true; }; // true: we show the error ourselves
    globalThis.turnstile.render(box, { sitekey, callback: done, "error-callback": stop, "timeout-callback": stop, "unsupported-callback": stop });
  });
}
