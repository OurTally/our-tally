"""A site that starts from saved elections has the same places, candidates and open seats, and adds them only once."""
# ruff: noqa: F401, F811 - fixtures are imported by name
from public_site import Site, account, auth, roomy_limits, site, web

from app import seed
from app.db import tx


def test_saved_elections_come_back_the_same(site: Site) -> None:
    with tx() as c:
        def rows() -> list[str]:
            return [r["row"] for t in seed.TABLES for r in c.execute(f"SELECT t::text AS row FROM {t} t ORDER BY id").fetchall()]

        saved, before = seed.save(c), rows()
        assert not seed.load(c, saved)  # there are elections
        c.execute("SET LOCAL session_replication_role = replica")  # our own rules let nobody empty a table
        c.execute("TRUNCATE elections CASCADE")  # with the forms of other tests, until the rollback
        c.execute("SET LOCAL session_replication_role = DEFAULT")
        assert seed.load(c, saved) and rows() == before
        c.rollback()
