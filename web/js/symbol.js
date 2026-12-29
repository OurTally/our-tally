// The picture a party has on the ballot, as the Registrar of Political Parties lists it.
import { h } from "./common.js";

export const symbol = (file) => file && h("img", { class: "symbol", src: `/web/parties/${file}`, alt: "", width: 28, height: 28, loading: "lazy" });
