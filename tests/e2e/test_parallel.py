"""Many people and the scraper at once, in random order, for about 30 seconds.
TEST_DB=test_e2e uv run pytest tests/e2e/test_parallel.py        E2E_SEED=7 E2E_SECONDS=30 to choose

The seed fixes who does what, not how the threads and workers interleave, so a failure may need several runs."""
import os
import random
import threading
import time
from collections import Counter
from collections.abc import Callable

from tests.e2e import paper as paper_
from tests.e2e.invariants import check_nothing_stuck, check_tables
from tests.e2e.moment import Moment
from tests.e2e.paper import Paper
from tests.e2e.people import Caller, Helper, Scraper, Staff, everyone_works
from tests.e2e.reader import Reader
from tests.e2e.stack import Stack

SEED, SECONDS = int(os.environ.get("E2E_SEED", "2027")), float(os.environ.get("E2E_SECONDS", "30"))
ELECTION, STATIONS, CANDIDATES = "random-order", 12, 5
FIELDS = [f"candidate_{n}" for n in range(1, CANDIDATES + 1)] + ["total", "rejected", "valid"]


class Chaos:
    def __init__(self, stack: Stack) -> None:
        self.stack, self.rng = stack, random.Random(SEED)
        self.scraper = Scraper(stack, ELECTION)
        self.admin = Staff(stack, 0, stack.accounts["admin"])
        self.reviewers = [Staff(stack, n, x) for n, x in enumerate(stack.accounts["reviewers"], 1)]
        self.reader = Reader(stack, ELECTION)
        self.scraper.set_up([400] * STATIONS, CANDIDATES)
        self.versions = {n: [self.paper(n)] for n in range(STATIONS)}  # every file each station has had
        self.scraper.upload(self.versions[0][0])  # early: kept, and read when the election opens
        stack.quiet()
        self.admin.open(ELECTION)
        self.wrong: set[tuple[str, str]] = set()
        self.registers = [400] * STATIONS
        self.done: Counter[str] = Counter()
        self.trouble: list[str] = []
        self.stop = threading.Event()

    def paper(self, n: int) -> Paper:
        cells = paper_.cells(self.rng, CANDIDATES, 400)
        odd = self.rng.random()
        if odd < 0.15:
            cells["total"] = ""
        elif odd < 0.3:
            cells["total"] = str(int(cells["total"]) + 5)
        return paper_.station_form(Paper(paper_.station_code(n), cells))

    def unsure(self, paper: Paper, rng: random.Random) -> None:
        """Make the AI misread one or two boxes, each model in its own way, so that no wrong number is ever agreed on."""
        for f in rng.sample(FIELDS, rng.randint(1, 2)):
            for k, who in enumerate(("one", "two", "strong")):
                self.stack.ai.misread.setdefault((paper.sha, who), {})[f] = str(301 + k)

    # What can happen ------------------------------------------------------------------------------------------
    def new_file(self, rng: random.Random) -> None:
        n = rng.randrange(STATIONS)
        with self.lock:
            paper = self.paper(n)
            self.versions[n].append(paper)
        self.stack.eyes.add(paper)
        if rng.random() < 0.5:
            self.unsure(paper, rng)
        self.scraper.upload(paper)

    def old_file(self, rng: random.Random) -> None:
        self.scraper.upload(rng.choice(self.versions[rng.randrange(STATIONS)]))

    def ward(self, rng: random.Random) -> None:
        with self.lock:
            forms = [v[-1] for v in self.versions.values()]
        change = {(rng.choice(forms).code, "candidate_1"): str(rng.randint(40, 60))} if rng.random() < 0.5 else {}
        self.scraper.upload(paper_.ward_form(forms, change))

    def register(self, rng: random.Random) -> None:
        n = rng.randrange(STATIONS)
        self.registers[n] = rng.choice((5, 400, 401))
        sent = self.scraper.put("/polling-stations", [self.scraper.station(n, self.registers[n])])
        if "change_id" in sent:  # not when nothing changes
            self.admin.send("POST", f"/admin/approvals/{sent['change_id']}", json={"approve": True, "reason": "A new register."})

    def mark(self, rng: random.Random) -> None:
        who = Caller(f"198.18.{rng.randrange(200)}.{rng.randrange(200)}", "someone reading")
        with self.stack.db() as c:
            found = c.execute("SELECT current_version_id AS id FROM forms WHERE station_id IS NOT NULL AND current_version_id IS NOT NULL").fetchall()
        if found:
            problem = rng.choice(("wrong_number", "wrong_number", "wrong_number", "bad_photo", "wrong_station"))
            body = {"version_id": rng.choice(found)["id"], "problem": problem, "note": "a private note",
                    "field": rng.choice(FIELDS) if problem == "wrong_number" else None}
            assert who.send("POST", "/reports", json=body).status_code in (200, 409)

    def read(self, rng: random.Random) -> None:
        """While everything moves, the total must still be the recount of the same moment."""
        for _ in range(5):
            m = Moment(self.stack)
            check_tables(m, self.wrong)
            if self.reader.check_total(m):
                self.done["totals compared while busy"] += 1
                return

    # Running it -------------------------------------------------------------------------------------------------
    lock = threading.Lock()

    def loop(self, name: str, rng: random.Random, act: Callable[[random.Random], object], rest: float) -> None:
        while not self.stop.is_set():
            try:
                act(rng)
                self.done[name] += 1
            except Exception as e:  # noqa: BLE001 - reported with the seed
                self.trouble.append(f"{name}: {type(e).__name__}: {str(e)[:4000]}")
                self.stop.set()
            time.sleep(rng.uniform(0, rest))

    def helper_acts(self, h: Helper) -> Callable[[random.Random], None]:
        def act(rng: random.Random) -> None:
            task = h.next()
            if task is None:
                return
            chance = rng.random()
            if chance < 0.05:
                h.send("POST", f"/claims/{task['claim_id']}/skip")
            elif chance < 0.10:
                h.send("POST", f"/claims/{task['claim_id']}/flag", json={"problem": rng.choice(("wrong_row", "bad_photo", "bad_close_up"))})
            elif chance > 0.02:
                h.answer(task)
                if chance > 0.9:
                    h.answer(task)  # a bad connection sends it twice

        return act

    def run(self, helpers: list[Helper]) -> None:
        jobs: list[tuple[str, Callable[[random.Random], object], float]] = [
            ("new file", self.new_file, 3), ("old file again", self.old_file, 2), ("ward form", self.ward, 8), ("mark", self.mark, 1),
            ("register", self.register, 5), ("total", self.read, 0.5)]
        jobs += [("review", lambda rng, r=r: r.review("Nobody can read this." if rng.random() < 0.05 else ""), 1.5) for r in self.reviewers]
        jobs += [("task", self.helper_acts(h), 1.5) for h in helpers]
        threads = [threading.Thread(target=self.loop, args=(name, random.Random(self.rng.random()), act, rest)) for name, act, rest in jobs]
        for t in threads:
            t.start()
        self.stop.wait(SECONDS)
        self.stop.set()
        for t in threads:
            t.join()


def test_random_order(stack: Stack) -> None:
    chaos = Chaos(stack)
    try:
        for (paper,) in chaos.versions.values():
            chaos.scraper.upload(paper)
        chaos.ward(random.Random(1))
        stack.quiet()
        stack.run("-m", "app.known", "--limit", "60")
        helpers = [Helper(stack, n).start() for n in range(1, 13)]
        slip = random.Random(SEED + 1)
        for _ in range(5):
            for h in helpers:
                assert h.work(), "too few known items to earn trust"
        for h in helpers[:4]:  # some people often mistype, each in their own way
            h.think = lambda sha, field, text, h=h: str(500 + h.n) if slip.random() < 0.3 else text
        stack.ai.trouble_share = 0.05
        before = Moment(stack)
        stack.spot_checks(40)
        assert Moment(stack).recount() == before.recount() and len(Moment(stack).live) > len(before.live)
        chaos.run(helpers)
        stack.ai.trouble_share = 0
        assert not chaos.trouble, chaos.trouble
        for h in helpers:
            h.think = lambda sha, field, text: text
        helpers += [Helper(stack, n).start() for n in range(20, 26)]  # the first ones may have reached their limits
        stack.quiet()
        chaos.done["marks that got no closer look"] = stack.ten_minutes_pass()
        for _ in range(12):
            stack.quiet()
            everyone_works(helpers, chaos.rng)
            stack.quiet()
            if not any(r.review() for r in chaos.reviewers):
                break
            while any(r.review() for r in chaos.reviewers):
                pass
        m = Moment(stack)
        check_tables(m, chaos.wrong)
        chaos.reader.check(m, every_form=True)
        check_nothing_stuck(m)
        assert not m.doubted, f"{len(m.doubted)} tasks nobody could finish: {[(t['kind'], t['field'], t['state'], t['reason']) for t in m.doubted]}"
        assert not stack.ai.mistakes and not Caller.crashes, (stack.ai.mistakes, Caller.crashes)
    except BaseException:
        print(f"\nE2E_SEED={SEED} E2E_SECONDS={SECONDS:g}\n{dict(chaos.done)}\ncrashes: {Caller.crashes[:5]}\n{stack.log('api')[-4000:]}")
        raise
    print(dict(chaos.done))
