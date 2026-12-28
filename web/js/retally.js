// An admin asks for one form to be tallied again. Loaded only where an admin has signed in on this phone.
import ADMIN from "../text/en/admin.js";
import { api, h, t } from "./common.js";
import { askReason } from "./staff.js";
import { addText } from "./text.js";

addText(ADMIN);

export const retallyButton = (version) =>
  h("button", { type: "button", onclick: () => askReason(t("admin.retally"), t("admin.retally_about"), t("admin.retally_go"), async (reason) => {
    await api(`/admin/versions/${encodeURIComponent(version)}/retally`, { method: "POST", body: { reason } });
    location.reload();
  }) }, t("admin.retally"));
