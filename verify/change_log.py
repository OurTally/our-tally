"""Following the change log, and comparing the station rows with it. Part of verify.py."""
import json
import re
import zlib
from pathlib import Path

from problems import CannotCheck, clear, ok, problem, problems, show
from read_set import fetch, lines, progress, sha256


def check_log(manifest, path):
    """Each row carries the fingerprint of the row before it, so no row can be changed, added or removed unseen."""
    log, before = manifest["audit"], len(problems)
    if log["after_seq"] == 0 and log["after_hash"] != "0" * 64:
        problem("The change log does not begin at its beginning.")
    seq, last, hidden = check_links(path, log["after_seq"], log["after_hash"])
    if (seq, last) != (log["seq"], log["hash"]):
        problem("The change log does not end where the manifest says it does.")
    if len(problems) == before:
        ok(f"The change log is unbroken from row {log['after_seq'] + 1} to row {seq}." if seq > log["after_seq"]
           else "The change log has no new rows in this set.")
    if hidden:
        print(f"  NOTE     {hidden} row(s) of the log hold a number still being checked, or are about an election "
              "that is not open yet. Only their place in the log could be checked, not their text.")


def check_links(path, seq, last):
    """Follow the chain through one file. Returns the last row's number and fingerprint, and how many rows hide text."""
    hidden = 0
    for r in lines(path, "checking the change log"):
        if r["seq"] != seq + 1 or r["prev_hash"] != last:
            problem(f"The change log is broken between row {seq} and row {r['seq']}.")
        seq, last = r["seq"], r["hash"]
        if r["detail_text"] is None:
            hidden += 1
            continue
        text = "|".join([str(seq), r["at"], r["actor"], r["action"], r["detail_text"], r["prev_hash"]])
        if sha256(text.encode()) != last:
            problem(f"Row {seq} of the change log was changed after it was written.")
    return seq, last, hidden


def older_logs(place, manifest, folder):
    """The change logs of the sets before this one, newest first, as far back as they can be read."""
    parent, log = place.rpartition("/")[0], manifest["audit"]
    while manifest["previous"] and log["after_seq"]:
        name = manifest["previous"]
        if not re.fullmatch(r"[0-9TZ.]+Z", name):
            raise CannotCheck("The manifest names an earlier set in a strange way.")
        progress(f"the change log of the earlier set {name}", now=True)
        found, data = fetch(f"{parent}/{name}", "manifest.json", folder), fetch(f"{parent}/{name}", "audit.jsonl", folder)
        if found is None or data is None:
            return
        manifest = json.loads(found.read_bytes())
        older = manifest["audit"]
        seq, last, _ = check_links(data, older["after_seq"], older["after_hash"])
        if (seq, last) != (log["after_seq"], log["after_hash"]):
            problem(f"The change log of the earlier set {name} does not lead to the one after it.")
            return
        log = older
        yield data, log["after_seq"] == 0


class Numbers:
    """The numbers in the station rows and in the change log, on the disk. All of one form are in the same one of 64 parts,
    so that later only one part at a time has to be in memory."""

    def __init__(self, folder):
        self.rows = [(Path(folder) / f"rows-{n}").open("w", encoding="utf-8") for n in range(64)]
        self.log = [(Path(folder) / f"log-{n}").open("w", encoding="utf-8") for n in range(64)]

    def add_row(self, row):
        numbers = {f: (x["as_written"], x["value"], x["mark"]) for f, x in row["fields"].items() if x["mark"] != "being_checked"}
        if numbers:
            write(self.rows, row["version_id"], [row["version_id"], row["station_code"], row["office"], numbers])

    def add_log(self, path):
        for r in lines(path, "sorting the change log"):
            if r["action"] not in ("settled", "corrected", "read_again"):
                continue
            detail = r["detail"] if r["detail_text"] is None else json.loads(r["detail_text"])
            if r["action"] == "read_again":
                accepted, removed = {}, list(detail.get("removed", {}))
            else:
                accepted, removed = detail.get("values") or {detail.get("field"): detail.get("new")}, []
            for field, x in accepted.items():
                seen = isinstance(x, dict) and x.get("mark") != "being_checked"
                accepted[field] = (x["as_written"], x["value"], x["mark"]) if seen else None
            write(self.log, detail.get("version_id"), [detail.get("version_id"), removed, list(accepted.items())])

    def close(self):
        for part in (*self.rows, *self.log):
            part.close()

    def parts(self):
        """For each part: its station rows, and the last accepted number of every box. None: its row in the log is hidden."""
        self.close()
        for n, (rows, log) in enumerate(zip(self.rows, self.log)):
            progress(f"comparing the numbers with the change log, {n * 100 // 64}%")
            numbers = {}
            for version, removed, accepted in lines(Path(log.name)):
                for field in removed:
                    numbers.pop((version, field), None)
                for field, x in accepted:
                    numbers[version, field] = x
            yield lines(Path(rows.name)), numbers


def write(parts, version, what):
    print(json.dumps(what), file=parts[zlib.crc32(str(version).encode()) % 64])


def check_against_log(place, manifest, files, numbers, folder):
    """The numbers in the station rows must be the ones the change log says were accepted."""
    before, logs, complete = len(problems), [files["audit.jsonl"][0]], manifest["audit"]["after_seq"] == 0
    for path, first in older_logs(place, manifest, folder):
        logs.insert(0, path)
        complete = complete or first
    for path in logs:
        numbers.add_log(path)
    same = unknown = 0
    for rows, accepted in numbers.parts():
        for version, station, office, fields in rows:
            for field, ours in fields.items():
                key, where = (version, field), f"Station {station}, {office}, {field}"
                logged = accepted.get(key)
                if key not in accepted and complete:
                    problem(f"{where}: this number has no row in the change log.")
                elif logged is None:
                    unknown += 1
                elif logged != ours:
                    problem(f"{where}: the station row says {show(ours[1])}, but the change log says {show(logged[1])}.")
                else:
                    same += 1
    if len(problems) == before:
        ok(f"{same} number(s) in the station rows are the ones in the change log.")
    if unknown:
        clear()
        print(f"  NOTE     {unknown} number(s) could not be compared with the change log: their row is in an earlier set "
              "that is not here, or its text was hidden when it was published.")
