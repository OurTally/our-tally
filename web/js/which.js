// Which election and which office a page is about: from its address, otherwise the newest election and its first office.
import { api, named, OFFICES, openElections, params } from "./common.js";

/** Null when no election is open yet. `office` is missing when the election has no seats yet. */
export async function which() {
  const elections = await openElections();
  if (!elections.length) return null;
  const election = elections.find((e) => [named()[0], params().get("election")].includes(e.slug) || e.id === params().get("election")) ?? elections[0];
  const { offices } = await api(`/elections/${encodeURIComponent(election.id)}/seats?limit=1`);
  const here = OFFICES.filter((o) => offices.includes(o)), wanted = named()[1]?.replaceAll("-", "_") ?? params().get("office");
  return { elections, election, offices: here, office: here.includes(wanted) ? wanted : here[0] };
}
