// The picture of the number to type. It is a small box, shown large. When an official wrote outside the box, the picture is
// the whole row: long and low, so it slides sideways and nothing is cut off.
import { h, message, openPhoto, t } from "./common.js";

export const failed = () => message(t("help.photo_failed"), "bad");

/** Fetch a picture before it is shown. Null when it does not load. */
export const fetched = (src) => new Promise((done) => {
  const image = h("img", { src }), giveUp = setTimeout(() => done(null), 30000);
  const end = (result) => () => { clearTimeout(giveUp); done(result); };
  image.addEventListener("load", end(image));
  image.addEventListener("error", end(null));
});

/** `image` has loaded, or is null. */
export function rowPicture(task, label, image) {
  if (image && image.naturalWidth > image.naturalHeight * 5) return sliding(image, label); // this is the whole row already
  const box = image ? h("button", { type: "button", class: "close-up box", onclick: () => openPhoto(task.close_up_url, label) }, image) : failed();
  const row = task.whole_row_url && h("button", { type: "button", class: "plain", onclick: () => {
    const slide = sliding(h("img", { src: task.whole_row_url, alt: label }), label);
    row.remove();
    box.replaceWith(...slide);
    slide[0].focus({ preventScroll: true });
  } }, t("help.whole_row"));
  return [box, row];
}

/** The number stands at the right end of a row, after the printed name. */
export const toNumber = (slide) => { slide.scrollLeft = slide.scrollWidth; };

/** Two parts: the picture, and a line that says it slides. */
function sliding(image, label) {
  const slide = h("div", { class: "close-up slide", tabindex: "0", role: "region", "aria-label": label }, image);
  image.addEventListener("load", () => toNumber(slide));
  image.addEventListener("error", () => slide.replaceWith(failed()));
  return [slide, h("p", { class: "soft" }, t("help.slide"))];
}
