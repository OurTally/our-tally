"""One election with its scraper, staff, helpers and reader, and what they do in the step by step tests."""
import random

from tests.e2e import paper as paper_
from tests.e2e.invariants import check_nothing_stuck, check_tables
from tests.e2e.moment import Moment
from tests.e2e.paper import Paper
from tests.e2e.people import Caller, Helper, Row, Scraper, Staff, everyone_works
from tests.e2e.reader import Reader
from tests.e2e.stack import REPO, SITE, Stack


class World:
    def __init__(self, stack: Stack, election: str, papers: list[Paper]) -> None:
        self.stack, self.election, self.papers, self.rng = stack, election, papers, random.Random(2027)
        self.scraper = Scraper(stack, election)
        self.admin = Staff(stack, 0, stack.accounts["admin"])
        self.reviewers = [Staff(stack, n, x) for n, x in enumerate(stack.accounts["reviewers"], 1)]
        self.reader = Reader(stack, election)
        self.helpers: list[Helper] = []
        self.wrong: set[tuple[str, str]] = set()  # numbers the AI was made to misread, until people correct them

    def check(self, every_form: bool = False) -> Moment:
        self.stack.quiet()
        m = Moment(self.stack)
        check_tables(m, self.wrong)
        self.reader.check(m, every_form)
        check_nothing_stuck(m)
        assert not self.stack.ai.mistakes and not Caller.crashes, (self.stack.ai.mistakes, Caller.crashes)
        return m

    def verify_published_set(self) -> None:
        """Store a set of results and check it the way anyone can."""
        self.stack.run("-m", "app.snapshots", self.election)
        self.stack.run(str(REPO / "verify/verify.py"), f"{SITE}/files/results/{self.election}")

    def state(self, n: int, m: Moment | None = None) -> Row:
        """Station n as the public sees it."""
        m = m or Moment(self.stack)
        form = next(f for f in m.a_forms if f["code"] == paper_.station_code(n))
        page: Row = self.reader.get(f"/forms/{form['id']}")
        numbers = {v["candidate"]: v for v in page["votes"]} | {"total": page["total_valid_votes"]} | page["counts"]
        return page | {"numbers": numbers, "asked": {t["field"] for t in m.doubted if t["version_id"] == form["current_version_id"]}}

    def register(self, n: int, voters: int) -> None:
        """The scraper sends a new number of registered voters, and an admin approves it."""
        sent = self.scraper.put("/polling-stations", [self.scraper.station(n, voters)])
        assert sent["status"] == "waiting"
        self.admin.post(f"/admin/approvals/{sent['change_id']}", {"approve": True, "reason": "The register changed."})

    def report(self, n: int, field: str | None, problem: str = "wrong_number") -> None:
        public = Caller(f"198.18.0.{n}", "someone reading")
        body = {"version_id": self.state(n)["version"], "problem": problem, "field": field, "note": "a private note"}
        assert public.post("/reports", body) == {"received": True}

    def misread(self, n: int, changes: dict[str, str], who: tuple[str, ...] = ("one", "two", "strong")) -> None:
        for w in who:
            self.stack.ai.misread[self.papers[n].sha, w] = changes

    def review_all(self) -> list[Row]:
        cases = []
        while found := [case for r in self.reviewers if (case := r.review())]:
            cases += found
        return cases

    def finish(self) -> None:
        """Helpers and reviewers work until there is nothing left."""
        for _ in range(10):
            self.stack.ten_minutes_pass()
            everyone_works(self.helpers, self.rng)
            self.stack.quiet()
            if not self.review_all():
                return
        raise AssertionError("the work never ends")
