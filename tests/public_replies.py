"""Everything the public can read of one form, to look for numbers that must not be there."""
import uuid

from public_site import Site, form_of, sql

from app.db import tx


def everything(site: Site, version: str) -> str:
    """Every public reply that could show a number of this form."""
    form, seat = form_of(version), site.seat()
    station_id = site.form(version)["station"]["id"]
    seq = sql("SELECT coalesce(min(seq), 1) - 1 AS n FROM audit_log WHERE detail->>'version_id' = %s", version)[0]["n"]
    paths = (f"/forms/{form}", f"/forms/{form}/history", f"/stations/{station_id}", f"/exports/{site.id}.csv",
             f"/results?election={site.id}&seat={seat}", f"/audit?after={seq}&limit=2000", "/snapshots/latest")
    replies = [site.web.get(p) for p in paths]
    assert [r.status_code for r in replies] == [200] * len(paths)
    return "\n".join(r.text for r in replies)


def reading(version: str, which: str, **values: int) -> None:
    with tx() as c:
        r = c.execute("""INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, raw)
                         VALUES (%s, 1, %s, 'secret-model-name', %s, 'i', '{}') RETURNING id""",
                      (version, which, uuid.uuid4().hex)).fetchone()
        assert r
        for f, n in values.items():
            c.execute("INSERT INTO reading_values (reading_id, field, as_written, value, mark) VALUES (%s, %s, %s, %s, 'written')",
                      (r["id"], f, str(n), n))
