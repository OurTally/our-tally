// Admin: visits by helpers and staff, and the ones that need a look.
import { api, h, load, message, moment, query, show, t } from "./common.js";
import { hasText } from "./text.js";
import { askReason } from "./staff.js";

const suspend = (s, done) => h("button", { type: "button", onclick: () => askReason(t("sessions.suspend_title"),
  t("sessions.suspend_about"), t("sessions.suspend"), async (reason) => {
    const reply = await api(`/admin/sessions/${encodeURIComponent(s.id)}?${query({ reason })}`, { method: "DELETE" });
    const settled = reply.recheck?.length ?? 0;
    done([t("sessions.suspended", { n: reply.answers_no_longer_counted }), settled && t("sessions.recheck", { n: settled })].filter(Boolean).join(" "));
  }) }, t("sessions.suspend"));

const facts = (s) => [
  h("p", {}, h("b", {}, s.suspended ? t("sessions.is_suspended", { device: s.device }) : s.device)),
  h("p", { class: "soft small" }, t("staff.seen", { started: moment(s.started_at), seen: moment(s.last_seen_at) })),
];

export function suspectsPart() {
  const box = h("div");
  const since = h("select", { id: "since" }, ["1 day", "1 hour", "7 days", "30 days"].map((time) => h("option", { value: time }, t(`sessions.${time}`))));
  const fill = async (note) => {
    const { suspects } = await api(`/admin/suspects?${query({ since: since.value })}`);
    show(box, note && message(note), suspects.length ? h("ul", { class: "rows" }, suspects.map((s) => h("li", { class: "block visit" }, facts(s),
      h("ul", {}, s.signals.map((sign) => h("li", {}, hasText(`sign.${sign}`) ? t(`sign.${sign}`, s) : sign))),
      h("p", { class: "soft small" }, t("sessions.network"), " ", h("span", { class: "code" }, s.network), ", ", t("sessions.browser"), " ", h("span", { class: "code" }, s.browser),
        ". ", t("sessions.nearby", { n: s.nearby_networks })),
      !s.suspended && suspend(s, fill)))) : h("p", {}, t("sessions.no_signs")));
    if (note) box.scrollIntoView(); // the row was far down, the note is at the top
  };
  since.addEventListener("change", () => load(box, () => fill()));
  load(box, () => fill());
  return h("section", {}, h("h2", {}, t("sessions.look")), message(t("sessions.care")), h("div", { class: "field" }, h("label", { for: "since" }, t("sessions.since")), since), box);
}

export function sessionsPart() {
  const box = h("div");
  const kind = h("select", { id: "kind" }, h("option", { value: "helper" }, t("sessions.helpers")), h("option", { value: "staff" }, t("sessions.staff")));
  let network = "";
  const fill = async (note) => {
    const rows = h("ul", { class: "rows" });
    show(box, note && message(note),
      network && h("p", {}, t("sessions.only"), " ", h("span", { class: "code" }, network), " ", h("button", { type: "button", class: "plain", onclick: () => only("") }, t("sessions.all"))), rows);
    await page(rows);
    if (note || network) box.scrollIntoView();
  };
  const only = (code) => { network = code; load(box, () => fill()); };
  const page = async (rows, cursor) => {
    const reply = await api(`/admin/sessions?${query({ kind: kind.value, network, cursor })}`);
    if (!reply.sessions.length && !cursor) return rows.replaceWith(h("p", {}, t("sessions.none")));
    rows.append(...reply.sessions.map((s) => (kind.value === "staff" ? staffRow(s) : helperRow(s))));
    if (!reply.next_cursor) return;
    const more = h("button", { type: "button", onclick: async () => {
      more.disabled = true;
      try { await page(rows, reply.next_cursor); more.remove(); }
      catch (error) { more.disabled = false; more.textContent = t("button.failed", { error: error.message }); }
    } }, t("button.more"));
    rows.after(more);
  };
  const helperRow = (s) => h("li", { class: "block visit" }, facts(s),
    h("p", {}, t("sessions.answers", { n: s.answers, right: s.known_right, wrong: s.known_wrong }), " ", t(s.trusted ? "sessions.trusted" : "sessions.not_trusted")),
    h("p", {}, t("sessions.on_network", { n: s.helpers_on_network }), " ", h("button", { type: "button", class: "plain", onclick: () => only(s.network) }, t("sessions.see_them"))),
    !s.suspended && suspend(s, fill));
  const staffRow = (s) => h("li", { class: "block visit" }, h("p", {}, h("b", {}, s.handle), ` (${s.role})`), facts(s),
    s.ended_at || new Date(s.expires_at) < Date.now() ? h("p", {}, t("sessions.ended")) : h("button", { type: "button", onclick: () => askReason(t("sessions.end_title"), t("sessions.end_about", { who: s.handle }), t("staff.end"),
      async (reason) => { await api(`/admin/sessions/${encodeURIComponent(s.id)}?${query({ reason })}`, { method: "DELETE" }); await fill(t("sessions.end_done")); }) }, t("staff.end")));
  kind.addEventListener("change", () => only(""));
  load(box, () => fill());
  return h("section", {}, h("h2", {}, t("sessions.title")), h("div", { class: "field" }, h("label", { for: "kind" }, t("sessions.show")), kind), box);
}
