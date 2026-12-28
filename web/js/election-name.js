// What people help to tally, inside a sentence: "the Ol Kalou by-election", "Kenya's 2027 general election".
import { openElections, t } from "./common.js";

let open = [], last = null;
/** Ask once which elections are open. Without an answer the words are "the votes". */
export const askElection = () => openElections().then((all) => { open = all.filter((e) => e.status === "open"); }, () => {});

/** The words for one election of the API: { name, held_on }. */
export function electionWords({ name, held_on: day }) {
  const year = day.slice(0, 4);
  if (/\bby-election\b/.test(name)) return t("tallied.by", { name: name.replace(/^the /i, "").replace(/,? *\(?\d{4}\)?$/, "") });
  if (/president/i.test(name)) return t("tallied.president", { year });
  return t(/general/i.test(name) ? "tallied.general" : "tallied.any", { year });
}

/** The election of the number on the screen. */
export const nowReading = (election) => { last = election; };

/** One open election by its name, two by-elections by both names, otherwise the election of the last number. */
export function tallied() {
  if (open.length === 1) return electionWords(open[0]);
  const names = open.map(({ name }) => name.match(/^(?:the )?(.+) by-election$/i)?.[1]);
  if (names.length === 2 && names.every(Boolean)) return t("tallied.two", { a: names[0], b: names[1] });
  return last ? electionWords(last) : t("tallied.any");
}
