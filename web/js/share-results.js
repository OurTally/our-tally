// Share a results page: always how much is tallied and when, never who is ahead.
import { moment, officeName, resultsPage, t } from "./common.js";
import { electionWords } from "./election-name.js";
import { tallyWords } from "./lead.js";
import { sharing } from "./share.js";

const SMS = 160;

/** `state()` gives what the page shows at the moment of the tap. The time is that of the numbers, not of the tap. */
export const shareResults = (state) => sharing(t("results.share"), () => {
  const { election, office, path, forms, result, asOf } = state(), done = forms.waiting + forms.missing === 0;
  const values = { place: path.length ? path[path.length - 1].name : t("home.kenya"), office: officeName(office), forms: tallyWords(forms),
    time: moment(result?.updated_at ?? asOf), votes: electionWords(election), next: t(done ? "results.see" : "results.finish") };
  // The whole address, so that it still opens the same page after the next election.
  const link = `${location.origin}${resultsPage(election, office, path)}?shared`;
  const short = ["results.message_sms", "results.message_brief"].map((key) => t(key, values));
  return { link, long: t("results.message", values), short: short.find((text) => text.length + 1 + link.length <= SMS) ?? short[1] };
});
