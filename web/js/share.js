// Ask others to help: plain links that open the person's own WhatsApp or SMS. Nothing is loaded from outside, and nothing
// here says who shared. The link never chooses a form or an area, so no group can steer who reads which number.
import { h, svg, t } from "./common.js";

// WhatsApp's own sign, unchanged and in its own green, from Simple Icons. The other two are ours.
const WHATSAPP = "M17.472 14.382c-.297-.149-1.758-.867-2.03-.967-.273-.099-.471-.148-.67.15-.197.297-.767.966-.94 1.164-.173.199-.347.223-.644.075-.297-.15-1.255-.463-2.39-1.475-.883-.788-1.48-1.761-1.653-2.059-.173-.297-.018-.458.13-.606.134-.133.298-.347.446-.52.149-.174.198-.298.298-.497.099-.198.05-.371-.025-.52-.075-.149-.669-1.612-.916-2.207-.242-.579-.487-.5-.669-.51-.173-.008-.371-.01-.57-.01-.198 0-.52.074-.792.372-.272.297-1.04 1.016-1.04 2.479 0 1.462 1.065 2.875 1.213 3.074.149.198 2.096 3.2 5.077 4.487.709.306 1.262.489 1.694.625.712.227 1.36.195 1.871.118.571-.085 1.758-.719 2.006-1.413.248-.694.248-1.289.173-1.413-.074-.124-.272-.198-.57-.347m-5.421 7.403h-.004a9.87 9.87 0 01-5.031-1.378l-.361-.214-3.741.982.998-3.648-.235-.374a9.86 9.86 0 01-1.51-5.26c.001-5.45 4.436-9.884 9.888-9.884 2.64 0 5.122 1.03 6.988 2.898a9.825 9.825 0 012.893 6.994c-.003 5.45-4.437 9.884-9.885 9.884m8.413-18.297A11.815 11.815 0 0012.05 0C5.495 0 .16 5.335.157 11.892c0 2.096.547 4.142 1.588 5.945L.057 24l6.305-1.654a11.882 11.882 0 005.683 1.448h.005c6.554 0 11.89-5.335 11.893-11.893a11.821 11.821 0 00-3.48-8.413Z";
const BUBBLE = "M3 4h18v13H11l-5 4v-4H3zM8 10.5h.01M12 10.5h.01M16 10.5h.01";
const CHAIN = "M10 14a4.5 4.5 0 0 0 6.4 0l3.2-3.2a4.5 4.5 0 0 0-6.4-6.4L12 5.6M14 10a4.5 4.5 0 0 0-6.4 0l-3.2 3.2a4.5 4.5 0 0 0 6.4 6.4l1.2-1.2";
const FRAME = "M4 3h16v18H4zM4 17l5-5 4 4 3-3 4 4M15 8h.01";
const sign = (d, look) => svg("svg", { class: look ?? "", viewBox: "0 0 24 24", "aria-hidden": "true" }, svg("path", { d }));

/** One short block: `title`, then WhatsApp, SMS and Copy link. `words()` gives {link, long, short} at the moment of the tap:
    `short` is for an SMS. The link comes last, so that WhatsApp shows its preview. With a `look` also a picture of that
    level, for a WhatsApp Status. */
export function sharing(title, words, look) {
  const label = h("span", { "aria-live": "polite" }, t("share.copy"));
  const copy = async () => {
    const { long, link } = words();
    try {
      await navigator.clipboard.writeText(`${long} ${link}`);
      label.textContent = t("share.copied");
    } catch { label.textContent = link; } // it can still be copied by hand
  };
  const whatsapp = () => `https://wa.me/?text=${encodeURIComponent(`${words().long} ${words().link}`)}`;
  const sms = () => `sms:?&body=${encodeURIComponent(`${words().short} ${words().link}`)}`;
  const fresh = (address) => (event) => { event.currentTarget.href = address(); };
  return h("div", { class: look ? "share four" : "share" }, h("p", {}, title), h("div", {},
    h("a", { class: "button", href: whatsapp(), onclick: fresh(whatsapp), target: "_blank", rel: "noopener noreferrer" }, sign(WHATSAPP, "whatsapp"), "WhatsApp"),
    matchMedia("(pointer: coarse)").matches && h("a", { class: "button", href: sms(), onclick: fresh(sms) }, sign(BUBBLE), "SMS"), // a computer has no SMS
    h("button", { type: "button", onclick: copy }, sign(CHAIN), label), look && statusButton(look)));
}

function statusButton(look) {
  const label = h("span", { "aria-live": "polite" }, t("share.status"));
  const button = h("button", { type: "button", onclick: async () => {
    button.disabled = true;
    try {
      const { shareStatus } = await import("./picture.js"); // only for people who want one
      await shareStatus(look);
      label.textContent = t("share.status");
    } catch { label.textContent = t("share.failed"); }
    button.disabled = false;
  } }, sign(FRAME), label);
  return button;
}
