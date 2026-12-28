"""The files that decide what counts. Every published set names the hash of each, so anyone can see which rules made it and
when they changed. tests/test_rule_files.py fails when a file that belongs here is missing."""
from pathlib import Path

from app.storage import sha256

ROOT = Path(__file__).parent.parent
RULES = (
    "app/rule_files.py",
    # Which file belongs to which form, and which one is current.
    "app/routes/uploads.py", "app/linking.py", "app/stations.py", "app/swapped.py", "app/opening.py", "app/waiting.py",
    "app/workers/which_station.py",
    "app/setup_kinds.py", "app/setup_changes.py", "app/routes/setup.py",
    # What AI reads, and when two readings agree.
    "app/workers/preprocess.py", "app/workers/form.py", "app/workers/questions.py", "app/workers/prompts.py",
    "app/workers/reading.py", "app/workers/first_pass.py", "app/workers/second_pass.py", "app/workers/agreeing.py",
    "app/workers/tables.py", "app/workers/layout.py", "app/workers/form_2017.py", "app/workers/ink.py", "app/workers/cuts.py",
    "app/workers/station_table.py", "app/workers/border.py", "app/workers/lines.py",
    "app/workers/officer_remarks.py",
    # Who is asked, which answers count, and when enough people agree.
    "app/tasks.py", "app/handout.py", "app/answers.py", "app/flags.py", "app/known.py", "app/practice.py", "app/sampling.py", "app/abuse.py",
    "app/sessions.py", "app/suspend.py", "app/own_work.py", "app/routes/helpers.py", "app/routes/reviews.py",
    "app/routes/corrections.py", "app/routes/reports.py", "app/routes/admin*.py", "app/upkeep.py",
    # Accepting numbers, the checks they must pass, and the tables that refuse anything else.
    "app/settle.py", "app/settling/*.py", "app/checks.py", "app/derived.py", "db/schema/*.sql",
    # Adding up and showing.
    "app/shown.py", "app/remarks.py", "app/shown_log.py", "app/totals.py", "app/snapshots.py",
)  # fmt: skip


def rule_files() -> list[str]:
    """Every one of them by name. A name that fits no file is a mistake, never skipped."""
    found: set[str] = set()
    for pattern in RULES:
        files = {str(p.relative_to(ROOT)) for p in ROOT.glob(pattern)}
        if not files:
            raise FileNotFoundError(pattern)
        found |= files
    return sorted(found)


def hashes() -> dict[str, str]:
    return {name: sha256((ROOT / name).read_bytes()) for name in rule_files()}
