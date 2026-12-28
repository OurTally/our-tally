"""Check a published set of OurTally results yourself. Needs only Python 3.9 or newer and the files beside this one.

    python3 verify.py ADDRESS_OR_FOLDER
    python3 verify.py ADDRESS_OR_FOLDER --compare ANOTHER_COPY
    python3 verify.py ADDRESS_OR_FOLDER --save NEW_FOLDER

These files share no code with the OurTally website, on purpose: a mistake there is not repeated here."""
import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

from add_up import check_results
from change_log import Numbers, check_against_log, check_log
from problems import CannotCheck, ok, problem, problems
from read_set import NEEDED, lines, open_set


def compare(first, second):
    print("\nComparing the two copies")
    (a, a_files), (b, b_files) = first, second
    if (a["election"], a["snapshot"]) != (b["election"], b["snapshot"]):
        problem(f"These are not copies of the same set: one is {a['election']} {a['snapshot']}, the other is "
                f"{b['election']} {b['snapshot']}. Results change over time, so compare copies of one set.")
        return
    different = [n for n in sorted(a_files.keys() | b_files.keys()) if a_files.get(n, (0, 0))[1] != b_files.get(n, (0, 0))[1]]
    for name in different:
        problem(f"{name} is not the same in both copies.")
        if name.startswith("stations/") and name in a_files and name in b_files:
            rows = station_rows(a_files[name][0]) ^ station_rows(b_files[name][0])
            codes = sorted({code for code, _ in rows})
            print(f"           Stations that differ: {', '.join(codes[:20])}{' and more' if len(codes) > 20 else ''}")
    if not different:
        ok("The two copies are exactly the same.")


def station_rows(path):
    return {(r["station_code"], hash(json.dumps(r, sort_keys=True))) for r in lines(path, "comparing the stations")}


def save(files, folder):
    for name, (source, _) in files.items():
        path = Path(folder) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, path)
    print(f"\nSaved a copy in {folder}")


def check(place, folder):
    place, manifest, files = open_set(place, folder)
    if all(name in files for name in NEEDED):
        with tempfile.TemporaryDirectory(dir=folder) as parts:
            numbers = Numbers(parts)
            try:
                check_results(files, numbers.add_row)
                check_log(manifest, files["audit.jsonl"][0])
                check_against_log(place, manifest, files, numbers, folder)
            finally:
                numbers.close()  # Windows cannot remove a folder with open files
    else:
        print("  The totals were not added up again, because files are missing.")
    return manifest, files


def main():
    parser = argparse.ArgumentParser(description="Check a published set of OurTally results.")
    parser.add_argument("place", help="web address or folder of the results")
    parser.add_argument("--compare", metavar="PLACE", help="another copy of the same set")
    parser.add_argument("--save", metavar="FOLDER", help="keep a copy in this new folder")
    args = parser.parse_args()
    if args.save and Path(args.save).exists():
        sys.exit(f"{args.save} already exists. Choose a new folder, so no older copy is lost.")
    try:
        with tempfile.TemporaryDirectory(prefix="ourtally-") as folder:
            first = check(args.place, folder)
            if args.compare:
                compare(first, check(args.compare, folder))
            if args.save:
                save(first[1], args.save)
    except (CannotCheck, OSError) as e:
        print(f"\nCOULD NOT CHECK: {e}")
        return 2
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        problem(f"A file is damaged or not written the way this check expects ({type(e).__name__}: {e}).")
    if problems:
        print(f"\nRESULT: {len(problems)} PROBLEM(S) FOUND. Do not rely on these results until they are explained.")
        return 1
    print("\nRESULT: everything checked is consistent."
          "\nThis does not prove that a number was read correctly from its form. For that, open the form and look.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
