"""The volunteer leaderboard: only people who chose a name, and only how many answers they sent.

It never says whether an answer was right. Every answer sent counts, also on known items and from people whose answers
do not count towards X. The numbers are counted once an hour, up to the full hour, so when a number moves tells nothing.
People who are suspended or no longer trusted leave the board only with the first count of a new day.
Points give no say in the tally: nothing outside this file reads these tables."""
import re
import unicodedata

import psycopg

from app import tasks
from app.db import Conn, Row, audit
from app.errors import Problem

TOP = 10
LEVELS = [round(level ** 1.9) for level in range(51)]  # answers needed for each level, as in web/js/reward.js
OWN_WORDS = ("iebc", "ourtally", "electoral commission", "returning officer", "official", "admin", "uda", "odm", "jubilee",
             "wiper", "azimio", "kenya kwanza", "ford kenya", "kanu", "dap k")
ALIKE = str.maketrans("01345789i", "oleastbgl")  # characters that are read as each other
STRIKES = 3  # after this many names struck off, a phone cannot choose another
SENT = "answer IS NOT NULL AND answered_at < %(to)s"
SENT_BY = "helper_id = h.id AND answer IS NOT NULL AND answered_at >= coalesce(h.reset_at, '-infinity')"
WEEK = "date_trunc('week', %(to)s::timestamptz, 'Africa/Nairobi')"  # from Monday


def level_of(answers: int) -> int:
    return max(level for level, needed in enumerate(LEVELS) if answers >= needed)


# Names --------------------------------------------------------------------------------------------------------

def plain(text: str) -> str:
    """Lower case, without accents."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).lower()


def look(word: str) -> str:
    return word.translate(ALIKE).replace("rn", "m").replace("vv", "w")


def key_of(text: str) -> str:
    """The same for names that look the same: no case, accents or spaces, and 0 is O."""
    return look("".join(plain(text).split()))


def words_of(text: str) -> set[str]:
    """`Ruto2027` holds the word `ruto`, and `Rut0` does too."""
    found = plain(text)
    return {look(w) for w in re.findall(r"[a-z]+", found) + re.findall(r"[a-z0-9]+", found)}


def tidy(text: str) -> str:
    """The name as it will be shown. Only Latin letters, because letters of other alphabets can look the same."""
    name = " ".join(unicodedata.normalize("NFKC", text).split())
    if not 2 <= len(name) <= 20 or not all(ch == " " or re.fullmatch("[a-z0-9]+", plain(ch)) for ch in name):
        raise Problem(422, "name_not_valid", "Use 2 to 20 letters, digits and spaces.")
    if re.search(r"\d{7}", name.replace(" ", "")):
        raise Problem(422, "name_not_valid", "Do not use a phone number or an ID number.")
    return name


def holds(name: str, other: str) -> bool:
    """Is `other` in this name? Up to three letters only as a word of its own: ANC is in Nancy."""
    wanted = key_of(re.sub(r"[^\w ]", " ", other))
    return bool(wanted) and (wanted in key_of(name) if len(wanted) > 3 else wanted in words_of(name) | {key_of(name)})


def names_candidate(name: str, candidate: str, president: bool) -> bool:
    """The whole name, or two of its parts in any order. For president also one part, except the first name. One part
    of any other name is allowed: thousands of candidates share their names with everyone else."""
    parts = [p for p in re.findall(r"[^\W\d_]+", re.sub("['’]", "", candidate)) if len(p) > 1]
    if holds(name, candidate) or (president and any(holds(name, p) for p in parts[1:])):
        return True
    return len(words_of(name) & {key_of(p) for p in parts}) > 1


def is_allowed(c: Conn, name: str) -> bool:
    if any(holds(name, w) for w in OWN_WORDS) or c.execute(
            "SELECT 1 FROM leaderboard_strikes WHERE name_key = %s AND undone_at IS NULL", (key_of(name),)).fetchone():
        return False
    parties = c.execute("SELECT DISTINCT party FROM candidates WHERE party IS NOT NULL")
    if any(holds(name, r["party"]) for r in parties):
        return False
    people = c.execute("SELECT DISTINCT k.name, s.office = 'president' AS president FROM candidates k JOIN seats s ON s.id = k.seat_id")
    return not any(names_candidate(name, r["name"], r["president"]) for r in people)


def may_choose(c: Conn, helper_id: str) -> bool:
    return len(c.execute("SELECT 1 FROM leaderboard_strikes WHERE helper_id = %s AND undone_at IS NULL", (helper_id,)).fetchall()) < STRIKES


def join(c: Conn, helper_id: str, text: str) -> None:
    """Choose a name, or another one. The count is the one of the last full count, like everyone's."""
    c.execute("SELECT 1 FROM helpers WHERE id = %s FOR UPDATE", (helper_id,))
    if not may_choose(c, helper_id):
        raise Problem(403, "no_more_names", "Your names were taken off the leaderboard, so you cannot choose another.")
    name = tidy(text)
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended('name:' || %s, 0))", (key_of(name),))  # `strike` takes it too
    if not is_allowed(c, name):
        raise Problem(422, "name_not_allowed", "This name cannot be used here. Please choose another.")
    c.execute("""DELETE FROM leaderboard_reports WHERE name_id IN
                 (SELECT id FROM leaderboard_names WHERE helper_id = %s AND name_key <> %s)""", (helper_id, key_of(name)))
    try:
        c.execute(
            f"""INSERT INTO leaderboard_names (helper_id, name, name_key, answers) SELECT h.id, %(name)s, %(key)s, (SELECT count(*)
                FROM claims WHERE {SENT_BY} AND answered_at < (SELECT counted_to FROM leaderboard)) FROM helpers h WHERE h.id = %(helper)s
                ON CONFLICT (helper_id) DO UPDATE SET name = excluded.name, name_key = excluded.name_key,
                  id = CASE WHEN leaderboard_names.name_key = excluded.name_key THEN leaderboard_names.id ELSE new_id('nam') END""",
            {"helper": helper_id, "name": name, "key": key_of(name)})
    except psycopg.errors.UniqueViolation:
        raise Problem(409, "name_taken", "Someone else has this name, or one that looks like it. Please choose another.") from None


def leave(c: Conn, helper_id: str) -> None:
    c.execute("DELETE FROM leaderboard_names WHERE helper_id = %s", (helper_id,))


def forget(c: Conn, helper_id: str) -> None:
    """For a phone that is forgotten: nothing links it to a name any more. A struck name stays blocked for everyone."""
    leave(c, helper_id)
    c.execute("UPDATE leaderboard_strikes SET helper_id = NULL WHERE helper_id = %s", (helper_id,))


# The board ----------------------------------------------------------------------------------------------------

def count_again(c: Conn) -> None:
    """Count up to the last full hour, unless that was done. Whoever comes first does it; others see the old numbers."""
    due = c.execute("""SELECT date_trunc('hour', now()) AS to, (now() AT TIME ZONE 'Africa/Nairobi')::date AS today, checked_on
                       FROM leaderboard WHERE counted_to < date_trunc('hour', now()) FOR UPDATE SKIP LOCKED""").fetchone()
    if not due:
        return
    c.execute(f"""UPDATE leaderboard SET counted_to = %(to)s, checked_on = %(today)s, (week, all_time) =
                  (SELECT count(*) FILTER (WHERE answered_at >= {WEEK}), count(*) FROM claims WHERE {SENT})""", due)
    c.execute(f"""UPDATE leaderboard_names n SET answers = (SELECT count(*) FROM claims WHERE {SENT_BY} AND answered_at < %(to)s)
                  FROM helpers h WHERE h.id = n.helper_id""", due)
    if due["checked_on"] != due["today"]:
        c.execute("""UPDATE leaderboard_names n SET shown = NOT h.suspended AND (h.trusted OR h.known_right + h.known_wrong
                       < (SELECT (value #>> '{}')::int FROM settings WHERE key = 'new_helper_known_items'))
                     FROM helpers h WHERE h.id = n.helper_id""")


def board(c: Conn, helper_id: str | None) -> Row:
    """What everyone sees, and the caller's own row, which looks the same whether or not others can see it."""
    count_again(c)
    totals = c.execute("SELECT week, all_time, counted_to FROM leaderboard").fetchone()
    top = c.execute("SELECT id, name, answers FROM leaderboard_names WHERE shown ORDER BY answers DESC, name_key LIMIT %s", (TOP,)).fetchall()
    mine = c.execute(
        """SELECT n.id, n.name, n.answers, 1 + (SELECT count(*) FROM leaderboard_names o WHERE o.shown AND o.helper_id <> n.helper_id
             AND (o.answers > n.answers OR o.answers = n.answers AND o.name_key < n.name_key)) AS place
           FROM leaderboard_names n WHERE n.helper_id = %s""", (helper_id,)).fetchone()
    assert totals
    return {
        "numbers_read": {"this_week": totals["week"], "all_time": totals["all_time"]}, "counted_to": totals["counted_to"],
        "top": [{"place": n, **person(r)} for n, r in enumerate(top, 1)],
        "you": {"place": mine["place"], **person(mine)} if mine else None,
        "can_choose_name": helper_id is None or may_choose(c, helper_id),
    }


def person(row: Row) -> Row:
    return {"id": row["id"], "name": row["name"], "level": level_of(row["answers"]), "count": row["answers"]}


# Names that should not be there ---------------------------------------------------------------------------------

def report(c: Conn, name_id: str, network: str) -> None:
    """Counted once for each network. Reports only move a name up in the list of `names`: they never remove it."""
    c.execute("""INSERT INTO leaderboard_reports (name_id, network_sha) SELECT id, %s FROM leaderboard_names WHERE id = %s
                 ON CONFLICT DO NOTHING""", (network, name_id))


def names(c: Conn, start: int, most: int) -> list[Row]:
    """Every name on the board for staff, reported ones first. Never who chose it, or anything they answered."""
    return c.execute("""SELECT n.id, n.name, count(r.at) AS reports, min(r.at) AS first_reported_at FROM leaderboard_names n
                        LEFT JOIN leaderboard_reports r ON r.name_id = n.id GROUP BY n.id
                        ORDER BY count(r.at) DESC, n.name_key OFFSET %s LIMIT %s""", (start, most)).fetchall()


def struck(c: Conn) -> list[Row]:
    return c.execute("""SELECT id, name, reason, reset, at, undone_at FROM leaderboard_strikes ORDER BY at DESC LIMIT 100""").fetchall()


def strike(c: Conn, name_id: str, staff: Row, reason: str, reset: bool) -> None:
    """Take a name off at once. The public log never gets the name, because it can never forget.
    A reset waits for the phone's next request (`start_again`). Done now, answers that stop counting at this moment would
    show everyone which forms belong to the name in the log."""
    found = c.execute("SELECT helper_id, name_key FROM leaderboard_names WHERE id = %s", (name_id,)).fetchone()
    if found:
        c.execute("SELECT 1 FROM helpers WHERE id = %s FOR UPDATE", (found["helper_id"],))
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended('name:' || %s, 0))", (found["name_key"],))
    gone = c.execute("DELETE FROM leaderboard_names WHERE id = %s RETURNING helper_id, name, name_key", (name_id,)).fetchone()
    if not gone:
        raise Problem(404, "not_found", "This name is not on the leaderboard any more.")
    c.execute("""INSERT INTO leaderboard_strikes (id, helper_id, name, name_key, reason, reset, struck_by)
                 VALUES (%s, %s, %s, %s, %s, %s, %s)""",
              (name_id, gone["helper_id"], gone["name"], gone["name_key"], reason, reset, staff["id"]))
    if reset:
        c.execute("UPDATE helpers SET reset_due = true WHERE id = %s", (gone["helper_id"],))
    audit(c, staff["role"], "leaderboard_name_struck", {"reason": reason, "progress_reset": reset})


def undo(c: Conn, name_id: str, staff: Row, reason: str) -> bool:
    """The name may be chosen again. Progress that was reset does not come back. Returns whether there was a reset."""
    row = c.execute("""UPDATE leaderboard_strikes SET undone_by = %s, undone_at = now(), told = told OR NOT reset
                       WHERE id = %s AND undone_at IS NULL RETURNING reset""", (staff["id"], name_id)).fetchone()
    if not row:
        raise Problem(404, "not_found", "There is no such strike, or it was undone already.")
    audit(c, staff["role"], "leaderboard_strike_undone", {"reason": reason})
    return bool(row["reset"])


def start_again(c: Conn, helper_id: str) -> None:
    """Points, level and trust go back to zero. The volunteer stays the same one, so the phone never gets a number it
    already answered, a suspension stays, and so do answers on settled numbers. Others stop counting, as always when
    trust is lost."""
    helper = tasks.lock_helper(c, helper_id)
    if helper["reset_due"]:
        tasks.discount(c, helper_id)
        c.execute("""UPDATE helpers SET known_right = 0, known_wrong = 0, trusted = false, reset_due = false,
                       reset_at = clock_timestamp() WHERE id = %s""", (helper_id,))


def notice(c: Conn, helper_id: str | None) -> Row:
    """{"notice": ...} once after a strike, to add to a reply to that phone. Otherwise nothing."""
    told = c.execute("UPDATE leaderboard_strikes SET told = true WHERE helper_id = %s AND NOT told RETURNING reset", (helper_id,)).fetchall()
    return {"notice": {"name_removed": True, "progress_reset": any(r["reset"] for r in told)}} if told else {}
