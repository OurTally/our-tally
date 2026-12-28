// Every word on the pages is in web/text/<language>/. Another language is another folder with the same names.
import "./old.js";
import TEXT from "../text/en/public.js";

const numbers = new Intl.NumberFormat("en-KE");
const rules = new Intl.PluralRules("en");
export const num = (n) => (n === null || n === undefined ? "-" : numbers.format(n));

const SITE = TEXT["site.name"]; // {site} in any text

/** More words, for pages that few people open. */
export const addText = (more) => Object.assign(TEXT, more);
export const hasText = (name) => Object.hasOwn(TEXT, name);

/** The words called `name`, with {braces} filled in. A text with several forms is chosen by `n`. */
export function t(name, values = {}) {
  const text = TEXT[name];
  if (text === undefined) { console.error(`No text called ${name}`); return name; }
  const words = typeof text === "string" ? text : text[rules.select(values.n)] ?? text.other;
  return words.replace(/\{(\w+)\}/g, (_, key) => (key === "site" ? SITE : typeof values[key] === "number" ? num(values[key]) : values[key] ?? ""));
}
