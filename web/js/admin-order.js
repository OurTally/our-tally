// Admin: is the list of candidates in the order printed on the form? One seat at a time, beside a real form.
import { api, h, load, message, officeName, openPhoto, show, t } from "./common.js";
import { askReason } from "./staff.js";

const seatName = (s) => (s.office === "president" ? officeName(s.office) : `${officeName(s.office)}, ${s.area}`);

export async function orderScreen(election) {
  const path = `/admin/elections/${encodeURIComponent(election)}`;
  const box = h("div");
  let seats = [], open = 0; // `open`: the seat on the screen

  const refresh = async () => { seats = (await api(`${path}/ballot-order`)).seats.map((s) => ({ ...s, confirmed: s.confirmed || s.open })); };
  const next = () => { // the next one that is not confirmed, after this one or from the start
    const order = [...seats.keys()].map((n) => (open + 1 + n) % seats.length);
    return order.find((n) => !seats[n].confirmed);
  };
  const go = (n, note) => { open = n; draw(note); box.querySelector("h2")?.focus(); };

  async function confirm(seat, reason) {
    const done = await api(`${path}/ballot-order`, { method: "POST", body: { seat_id: seat.seat_id, list_sha256: seat.list_sha256, reason } });
    [seat.confirmed, seat.open] = [true, done.open];
    go(next() ?? open, t("admin.order_saved", { seat: seatName(seat) }));
  }
  const remove = (seat, k) => askReason(t("admin.remove_title", { name: k.name }), t("admin.remove_about"), t("admin.remove"), async (reason) => {
    await api(`${path}/remove-candidate`, { method: "POST", body: { seat_id: seat.seat_id, ballot_order: k.ballot_order, list_sha256: seat.list_sha256, reason } });
    await refresh();
    draw(t("admin.removed", { name: k.name }));
  });

  function picture(seat) {
    if (!seat.form_id) return h("p", { class: "message" }, t("admin.no_form_yet"));
    const url = `/admin/forms/${encodeURIComponent(seat.form_id)}/page`, label = t("admin.form_of", { seat: seatName(seat) });
    const image = h("img", { src: url, alt: label });
    const button = h("button", { type: "button", class: "form-page", "aria-label": t("admin.bigger", { label }), onclick: () => openPhoto(url, label) }, image);
    image.addEventListener("error", () => button.replaceWith(message(t("photo.failed"), "bad")));
    return button;
  }

  function draw(note) {
    const seat = seats[open], left = seats.filter((s) => !s.confirmed).length;
    if (!seat) return show(box, h("p", {}, t("admin.no_seats")));
    const names = seat.candidates ?? [], result = h("div", { "aria-live": "polite" });
    const yes = h("button", { type: "button", class: "main big", onclick: async () => {
      if (!seat.form_id) return askReason(t("admin.step_order"), t("admin.how_checked"), t("admin.order_yes_no_form"), (reason) => confirm(seat, reason));
      yes.disabled = true;
      try {
        await confirm(seat, t("admin.order_reason"));
      } catch (error) {
        yes.disabled = false;
        if (error.code === "list_changed") { await load(box, refresh); draw(error.message); } else show(result, message(error.message, "bad"));
      }
    } }, t(seat.form_id ? "admin.order_yes" : "admin.order_yes_no_form"));
    show(box, note && message(note),
      h("p", { class: "soft" }, left ? t("admin.seats_left", { n: left }) : t("admin.seats_done")),
      h("h2", { tabindex: "-1" }, seatName(seat)),
      h("div", { class: "sides photo" }, h("div", { class: "beside" }, picture(seat)), h("div", {},
        names.length ? h("ol", { class: "ballot" }, names.map((k) => h("li", { value: k.ballot_order }, h("b", {}, k.name), k.party && h("span", { class: "soft" }, ` ${k.party}`))))
          : h("p", {}, t("admin.no_candidates")),
        result, seat.confirmed && h("p", {}, h("b", {}, t("admin.order_ok"))),
        h("div", { class: "actions" }, !seat.confirmed && names.length > 0 && yes,
          seats.length > 1 && h("button", { type: "button", onclick: () => go(next() ?? (open + 1) % seats.length) }, t("admin.next_seat"))),
        names.length > 0 && !seat.open && h("details", {}, h("summary", {}, t("admin.order_wrong")), h("p", {}, t("admin.order_wrong_about")),
          h("ul", { class: "rows" }, names.map((k) => h("li", { class: "switch" }, h("p", {}, `${k.ballot_order}. ${k.name}`),
            h("button", { type: "button", onclick: () => remove(seat, k) }, t("admin.remove"))))))))
    );
    if (note) box.scrollIntoView(); // the note and the seat are at the top, the buttons far below
  }

  await refresh();
  open = Math.max(0, seats.findIndex((s) => !s.confirmed));
  draw();
  return [h("h1", {}, t("admin.step_order")), box];
}
