"""Two files that IEBC posted under each other's polling station.

Moving a form takes a reviewer (app/stations.py), with one exception: a pair where the paper leaves nothing to decide. On
both forms the QR code and the printed code must name the other's station, in the same seat. Then the files change
places, and each is read again as the form it is. One wrong code alone could be a printing mistake: a reviewer looks."""
from app import settle
from app.db import Conn, audit

# `a` carries the code of `b` twice, in the QR code and in print, and its own station's code nowhere.
NAMES = """({a}.prep->>'qr' = {b}s.code || left({b}f.form_type, 2) AND strpos({a}.prep->>'ocr', {b}s.code) > 0
  AND strpos({a}.prep->>'ocr', {a}s.code) = 0)"""
PAIR = f"""SELECT v.id AS one, w.id AS two, vf.id AS form_of_one, wf.id AS form_of_two
  FROM form_versions v JOIN forms vf ON vf.current_version_id = v.id JOIN stations vs ON vs.id = vf.station_id
  JOIN stations ws ON ws.election_id = vs.election_id AND ws.code = left(v.prep->>'qr', 15) AND ws.id <> vs.id
  JOIN forms wf ON wf.station_id = ws.id AND wf.seat_id = vf.seat_id AND wf.form_type = vf.form_type
  JOIN form_versions w ON w.id = wf.current_version_id
  WHERE v.id = %s AND {NAMES.format(a="v", b="w")} AND {NAMES.format(a="w", b="v")}
    AND NOT EXISTS (SELECT 1 FROM field_results WHERE version_id IN (v.id, w.id) AND field = 'station')"""  # a reviewer's word


def put_right(c: Conn, version_id: str) -> bool:
    """Change the two files' places, if this one is half of such a pair. The version must not be locked yet."""
    seen = c.execute(PAIR, (version_id,)).fetchone()
    if seen is None:
        return False
    c.execute("SELECT 1 FROM forms WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", ([seen["form_of_one"], seen["form_of_two"]],))
    if c.execute(PAIR, (version_id,)).fetchone() != seen:  # the other half was put right, or replaced, while we waited
        return False
    settle.let_go(c, seen["one"], seen["two"])
    for form_id, version in ((seen["form_of_one"], seen["two"]), (seen["form_of_two"], seen["one"])):
        audit(c, "system", "files_swapped", {"form_id": form_id, "version_id": version, "reason":
              "IEBC posted two forms under each other's polling station. The QR code and the printed code on both say so."})  # fmt: skip
        c.execute("UPDATE form_versions SET flags = array_append(flags, 'posted_under_other') WHERE id = %s", (version,))
        settle.make_current(c, form_id, version)
    return True


def was_moved(c: Conn, version_id: str) -> bool:
    """IEBC's address for this file is known to be the other station's: seeing it there again says nothing new."""
    return c.execute("SELECT 1 FROM form_versions WHERE id = %s AND 'posted_under_other' = ANY(flags)", (version_id,)).fetchone() is not None
