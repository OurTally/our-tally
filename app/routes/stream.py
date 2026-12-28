"""GET /results/stream sends open pages the newer results of a seat, so that they need not ask. A stream holds no thread and
no database connection: the results are read once for all of them."""
import asyncio
import logging
import random
import resource
import signal
import threading
import time
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from app import live
from app.errors import Problem
from app.limits import limit, network
from app.routes import public
from app.routes.news import news_of
from app.routes.reads import Id, reporter_of
from app.setup_kinds import Office
from app.shown import election_exists, one, snapshot

GAP = 7  # seconds between two messages about one seat, at least. More when many watch: about 250 pages ask each second
BEAT = 25  # seconds until the last message is sent again. Cloudflare gives up after 125, some mobile networks after 30
SLOW = 20  # seconds to take one message
LIFE = (20 * 60, 40 * 60)  # then the page connects again. This ends streams whose phone vanished without a word
# More pages than this ask every POLL_SECONDS instead. A quarter of the files this process may open, so that others get in.
MOST = min(10_000, resource.getrlimit(resource.RLIMIT_NOFILE)[0] // 4)
SURE = 10  # seconds. An election that becomes a draft again can be followed this much longer
MOST_EACH = 0.2  # the share one address may hold. In Kenya many phones share one


class Seat:
    def __init__(self, election: str, office: Office) -> None:
        self.election, self.office = election, office
        self.told, self.at = 0, 0.0  # the last number sent, and when
        self.waits: tuple[int, float] | None = None  # the first one after it, and when we saw it
        self.pages: set[Stream] = set()
        self.news = ""  # what comes with the last number, as JSON


seats: dict[int, Seat] = {}  # only those with an open stream
networks: Counter[str] = Counter()  # open streams of each address
connected = 0  # all of them
closing = False
log = logging.getLogger("ourtally")


class Stream(Response):
    media_type = "text/event-stream"

    def __init__(self, seat_id: int, seat: Seat, who: str) -> None:
        super().__init__(headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"})
        del self.headers["content-length"]
        self.seat_id, self.seat, self.who = seat_id, seat, who
        self.next: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.sent = 0

    def wake(self, _: Any = None) -> None:
        if not self.next.done():
            self.next.set_result(None)

    def message(self) -> bytes:
        spread = min(60, max(3, connected // 500))
        news = self.seat.news if 0 < self.sent < self.seat.told else ""  # not at the start, and only once
        self.sent = self.seat.told
        return (f"id: {self.seat.told}\nevent: changed\n"
                f'data: {{"seat": {self.seat_id}, "number": {self.seat.told}, "spread": {spread}{news}}}\n\n').encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        global connected
        loop, end = asyncio.get_running_loop(), time.monotonic() + random.uniform(*LIFE)
        gone = asyncio.ensure_future(hung_up(receive))
        gone.add_done_callback(self.wake)
        if self.seat_id not in seats:
            self.seat.told = (live.known(self.seat_id) or (0, 0.0))[0]
        self.seat = seats.setdefault(self.seat_id, self.seat)
        self.seat.pages.add(self)
        networks[self.who] += 1
        connected += 1
        beat = None
        try:
            await send({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
            while not (closing or gone.done()) and time.monotonic() < end:
                self.next = loop.create_future()
                beat = loop.call_later(BEAT, self.wake)
                async with asyncio.timeout(SLOW):
                    await send({"type": "http.response.body", "body": self.message(), "more_body": True})
                await self.next
                beat.cancel()
            async with asyncio.timeout(SLOW):
                await send({"type": "http.response.body", "body": b""})
        except TimeoutError:
            pass  # it does not read what we send
        finally:
            connected -= 1
            if beat:
                beat.cancel()
            gone.cancel()
            self.seat.pages.discard(self)
            if not self.seat.pages:
                seats.pop(self.seat_id, None)
            networks[self.who] -= 1
            if not networks[self.who]:
                del networks[self.who]


async def hung_up(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


async def tell() -> None:
    """Send what is new, once nobody would still be given an older answer, which is kept for up to half a minute."""
    gap = min(60, max(GAP, connected / 250))
    for seat_id, seat in list(seats.items()):
        last = live.known(seat_id) or await asyncio.to_thread(live.newest, seat_id)
        if last[0] <= seat.told:
            continue
        # The newest one if we can. On a busy night there is always something newer than an answer, so else the first one.
        seat.waits = seat.waits or last
        now = time.monotonic()
        ready = [n for n, since in (last, seat.waits) if not public.still_old(seat.election, seat_id, seat.office, since)]
        if not ready or now - seat.at < gap:
            continue
        number, seat.waits = ready[0], None
        try:
            seat.news = await asyncio.to_thread(news_of, seat.election, seat_id, seat.office)
        except Exception as e:  # noqa: BLE001 - the pages then ask by themselves, and other seats must not wait
            seat.news = ""
            log.warning("results: could not send those of seat %s: %s", seat_id, type(e).__name__)
        seat.told, seat.at = number, now
        for n, page in enumerate(list(seat.pages)):
            page.wake()
            if n % 200 == 199:
                await asyncio.sleep(0)  # let others in


async def watch() -> None:
    start = True
    while True:
        try:
            await asyncio.to_thread(live.look, start)
            start = False
            await tell()
        except Exception as e:  # noqa: BLE001 - nothing may end this. The next look reads what this one missed
            log.warning("results: could not look for new ones: %s", type(e).__name__)
        await asyncio.sleep(1)


def close() -> None:
    global closing
    closing = True
    for seat in list(seats.values()):
        for page in list(seat.pages):
            page.wake()


@asynccontextmanager
async def running(_: Any) -> AsyncIterator[None]:
    """One watcher for the whole process. When the server is told to stop, it waits for open replies before it tells us,
    so we hear the signal ourselves and end the streams at once."""
    global closing
    closing, loop = False, asyncio.get_running_loop()
    if threading.current_thread() is threading.main_thread():
        for number in (signal.SIGTERM, signal.SIGINT):
            before = signal.getsignal(number)
            if callable(before):
                def stop(signum: int, frame: Any, before: Any = before) -> None:
                    loop.call_soon_threadsafe(close)
                    before(signum, frame)
                signal.signal(number, stop)
    watcher = asyncio.create_task(watch())
    yield
    watcher.cancel()


router = APIRouter(lifespan=running)


_offices: dict[tuple[str, int], tuple[Office, float]] = {}  # the office of seats asked for, and until when that is sure
_asking: dict[tuple[str, int], asyncio.Future[Office]] = {}


def read_office(request: Request, election: str, seat: int) -> Office:
    if (election, seat) not in _offices:  # a seat that is known costs nothing worth counting
        limit("read", request, reporter_of(request))
    with snapshot() as c:
        election_exists(c, election)
        office: Office = one(c, "seat", "SELECT office::text FROM seats WHERE id = %s AND election_id = %s", (seat, election))["office"]
    live.newest(seat)
    _offices[election, seat] = office, time.monotonic() + SURE
    return office


async def office_of(request: Request, election: str, seat: int) -> Office:
    """After a restart every open page comes back at once, so the database is asked only once for all of them."""
    key = election, seat
    while True:
        office, until = _offices.get(key, ("mp", 0.0))  # nothing known: long over
        if time.monotonic() < until:
            return office
        if mine := key not in _asking:
            if len(_asking) >= 20:
                raise busy()
            _asking[key] = asyncio.ensure_future(run_in_threadpool(read_office, request, election, seat))
            _asking[key].add_done_callback(lambda _: _asking.pop(key))
        try:
            return await asyncio.shield(_asking[key])
        except HTTPException as e:
            if mine or e.status_code != 429:  # else someone else asked too often, not we
                raise


def busy() -> Problem:
    return Problem(503, "busy", "Many people are following the results now. Ask /results every minute instead.", {"Retry-After": "600"})


def room(who: str) -> None:
    if closing or connected >= MOST:
        raise busy()
    if networks[who] >= MOST * MOST_EACH:
        raise Problem(429, "too_many_tries", "Many people on your network are following the results. Ask /results every minute instead.",
                      {"Retry-After": "600"})


@router.get("/results/stream", include_in_schema=False)
async def stream(request: Request, election: str, seat: Id) -> Response:
    """What holds an outsider back is how many streams are open, not how often one is opened."""
    who = network(request)
    room(who)
    office = await office_of(request, election, seat)
    room(who)  # many may have waited with us
    return Stream(seat, Seat(election, office), who)
