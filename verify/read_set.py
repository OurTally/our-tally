"""Finding a set, on the web or in a folder, and checking that no file was changed. Part of verify.py."""
import hashlib
import json
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from problems import CannotCheck, ok, problem, problems

NEEDED = ("totals.json", "candidates.json", "flags.json", "rules.json", "register.jsonl", "audit.jsonl")
FILE_NAME = re.compile(r"([a-z_]+/)?[a-z_]+\.jsonl?")


def fetch(place, name, folder):
    """The path of one file here on the disk, or None if it is not there. From the web it is copied to `folder` first."""
    if not place.startswith(("http://", "https://")):
        path = Path(place) / name
        return path if path.is_file() else None
    path = Path(folder) / hashlib.sha256(f"{place}/{name}".encode()).hexdigest()
    request = urllib.request.Request(f"{place}/{name}", headers={"User-Agent": "ourtally-verify"})
    try:
        with urllib.request.urlopen(request, timeout=120) as reply, path.open("wb") as copy:
            shutil.copyfileobj(reply, copy, 1 << 20)
            if reply.length:  # the connection ended too early
                raise CannotCheck(f"{name} could not be downloaded completely. Try again.")
        return path
    except urllib.error.HTTPError as e:
        if e.code in (403, 404):
            return None
        raise


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(path):
    whole = hashlib.sha256()
    with path.open("rb") as file:
        for part in iter(lambda: file.read(1 << 20), b""):
            whole.update(part)
    return whole.hexdigest()


def open_set(place, folder):
    """Find the set and check every file against the fingerprint in its manifest. Returns (place, manifest, files), where
    `files` holds the path and the fingerprint of each file."""
    place = re.sub(r"/(latest|manifest)\.json$", "", place).rstrip("/")
    print(f"\nChecking {place}")
    path, expected = fetch(place, "manifest.json", folder), None
    if path is None:
        pointer = fetch(place, "latest.json", folder)
        if pointer is None:
            raise CannotCheck(f"There is no finished set of results at {place}")
        pointer = json.loads(pointer.read_bytes())
        if not re.fullmatch(r"[0-9TZ.]+Z", pointer["snapshot"]):
            raise CannotCheck("latest.json does not name a set of results.")
        place, expected = f"{place}/{pointer['snapshot']}", pointer["manifest_sha256"]
        path = fetch(place, "manifest.json", folder)
        if path is None:
            raise CannotCheck(f"The set {pointer['snapshot']} is unfinished or missing: it has no manifest.")
    data = path.read_bytes()
    if expected and sha256(data) != expected:
        problem("The manifest (the list of files) is not the one latest.json promises.")
    manifest = json.loads(data)
    print(f"  Election {manifest['election']}, results as they were at {manifest['at']}")
    print(f"  Fingerprint of this set: {sha256(data)}")
    files, names = {"manifest.json": (path, sha256(data))}, sorted({*manifest["files"], *NEEDED})
    for n, name in enumerate(names):
        if not FILE_NAME.fullmatch(name):
            raise CannotCheck(f"The manifest lists a file with a strange name: {name!r}")
        progress(f"file {n + 1} of {len(names)}: {name}", now=True)
        listed, path = manifest["files"].get(name), fetch(place, name, folder)
        if listed is None:
            problem(f"{name} is not in the manifest, so nothing vouches for it.")
        if path is None:
            problem(f"{name} is missing.")
            continue
        files[name] = path, fingerprint(path)
        if listed and files[name][1] != listed["sha256"]:
            problem(f"{name} was changed: it does not match its fingerprint in the manifest.")
    if not problems:
        ok(f"All {len(files) - 1} files are there and none was changed after the manifest was made.")
    return place, manifest, files


def lines(path, doing=None):
    """Each row of a file, one at a time. `doing` says in the progress line what they are read for."""
    size, done = path.stat().st_size or 1, 0
    with path.open("rb") as file:
        for line in file:
            done += len(line)
            if doing:
                progress(f"{doing}, {done * 100 // size}%")
            if line.strip():
                yield json.loads(line)


_last = 0.0


def progress(text, now=False):
    """One line that is written over again, only for a person who watches."""
    global _last
    if sys.stdout.isatty() and (now or time.monotonic() - _last > 0.5):
        _last = time.monotonic()
        sys.stdout.write(f"\r{text[:78]:78}")
        sys.stdout.flush()
