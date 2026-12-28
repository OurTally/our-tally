// The menu at the top of every admin page.
import { h, params, t } from "./common.js";

const PAGES = ["now", "people", "settings", "elections"];
export const here = PAGES.includes(params().get("page")) ? params().get("page") : "now";

export const nav = () => h("nav", { class: "pages", "aria-label": t("staff.admin") }, PAGES.map((name) =>
  h("a", { href: name === "now" ? "/admin" : `/admin?page=${name}`, "aria-current": name === here ? "page" : null }, t(`admin.page_${name}`))),
  h("a", { href: "/names" }, t("names.title")));
