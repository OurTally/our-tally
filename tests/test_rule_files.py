# ruff: noqa: F401, F811
"""Every file that decides what counts is in the published list of rules, also after someone splits one."""
import ast
import json
import re
from pathlib import Path

from public_site import Site, account, auth, fresh_answers, our_address, roomy_limits, site, web

from app import snapshots, storage
from app.rule_files import ROOT, rule_files

# These are used by the rules, but decide nothing about votes. Put a new file here only if that is true for it.
TOOLS = {
    "app/auth.py": "who may send files",
    "app/config.py": "reads the settings",
    "app/db.py": "opens the database and writes the change log",
    "app/errors.py": "the shape of error replies",
    "app/health.py": "whether everything works",
    "app/jobs.py": "the queues",
    "app/leaderboard.py": "how many answers volunteers sent",
    "app/limits.py": "how often someone may try",
    "app/open_file.py": "whether a file opens",
    "app/passkeys.py": "signing in",
    "app/routes/reads.py": "limits and headers of public pages",
    "app/staff_sessions.py": "who is signed in",
    "app/storage.py": "stores files",
    "app/workers/images.py": "turns and cleans pictures",
    "app/workers/ocr.py": "reads print, never a number that counts",
    "app/workers/openrouter.py": "sends a question to AI",
    "app/workers/spending.py": "limits what AI may cost",
    "app/workers/pace.py": "how fast work is done",
    "app/workers/steps.py": "pauses paid work",
    "app/workers/stream.py": "puts a streamed answer together",
}
WRITES = re.compile(r"\b(?:INSERT INTO|UPDATE|DELETE FROM) (?:field_results|proposed_results|corrections|forms|form_versions"
                    r"|readings|reading_values|tasks|claims|answers)\b")


def imported(file: str) -> set[str]:
    """The files of ours that this one uses."""
    names: set[str] = set()
    for n in ast.walk(ast.parse((ROOT / file).read_text())):
        if isinstance(n, ast.ImportFrom) and n.module:
            names |= {n.module, *(f"{n.module}.{x.name}" for x in n.names)}
        elif isinstance(n, ast.Import):
            names |= {x.name for x in n.names}
    paths = {name.replace(".", "/") + ".py" for name in names if name.startswith("app")}
    return {p for p in paths if (ROOT / p).is_file()}


def test_no_rule_uses_a_file_that_is_not_published() -> None:
    rules = rule_files()
    left_out = {used for file in rules if file.endswith(".py") for used in imported(file)
                if used not in rules and used not in TOOLS}
    assert not left_out, "add these to app/rule_files.py, or to TOOLS here if they decide nothing about votes"


def test_every_file_that_changes_votes_is_published() -> None:
    files = {str(p.relative_to(ROOT)) for p in Path(ROOT / "app").rglob("*.py")}
    left_out = {f for f in files if WRITES.search((ROOT / f).read_text())} - set(rule_files())
    assert not left_out, "add these to app/rule_files.py"


def test_the_exceptions_exist_and_a_set_names_every_rule(site: Site) -> None:
    assert all((ROOT / f).is_file() for f in TOOLS) and not set(TOOLS) & set(rule_files())
    site.status("open")
    site.settled()
    name = snapshots.publish(site.id)
    rules = json.loads(storage.get(f"results/{site.id}/{name}/rules.json"))["code_sha256"]
    assert set(rules) == set(rule_files()) >= {"app/settling/state.py", "app/handout.py", "app/answers.py", "app/flags.py"}
    assert rules["app/settle.py"] == storage.sha256((ROOT / "app/settle.py").read_bytes())
