// What a candidate is called at the top of the page. The full names, as on the ballot, are in the table of candidates.
const TITLES = new Set("dr hon eng prof rev fr mr mrs ms miss mzee amb adv arch cpa fcpa capt col gen maj lt sgt rtd sen gov bishop pastor".split(" "));
const plain = (text) => text.normalize("NFD").replace(/\p{M}/gu, "").replace(/[.,()]/g, "").toLowerCase();

function words(name) {
  const all = name.trim().split(/\s+/);
  while (all.length > 1 && TITLES.has(plain(all[0]))) all.shift();
  return all;
}
const first = (c) => words(c.name)[0];
const last = (c) => words(c.name).at(-1);
const both = (c) => [...new Set([first(c), last(c)])].join(" ");
const isInitial = (word) => /^\p{L}\.?$|^(\p{L}\.)+\p{L}?$/u.test(word);

/** "Sammy Waweru", or the full name when another candidate would be called the same. */
export const firstAndLast = (one, everyone) => (everyone.some((c) => c !== one && plain(both(c)) === plain(both(one))) ? one.name : both(one));

/** "Sammy". When another candidate has that name, first or last: "Waweru", then "Sammy Waweru", then the full name. */
export function shortName(one, everyone) {
  const taken = (word) => everyone.some((c) => c !== one && [first(c), last(c)].some((other) => plain(other) === plain(word)));
  return [first(one), last(one)].find((word) => !isInitial(word) && !taken(word)) ?? firstAndLast(one, everyone);
}
