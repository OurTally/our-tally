"""The first start opens one door for one admin, and none for anybody else."""
import pytest
from crowd_kit import one, sql

from app import first_start


def test_one_invitation_and_an_account_that_is_off(capsys: pytest.CaptureFixture[str]) -> None:
    sql("UPDATE staff SET passkeys = '[]', invite_expires = NULL")
    sql("DELETE FROM service_tokens")
    sql("DELETE FROM service_accounts")
    first_start.main()
    first_start.main()
    assert capsys.readouterr().out.count("#invite=") == 1
    assert sql("SELECT name, active FROM service_accounts") == [{"name": "scraper", "active": False}]
    sql("UPDATE staff SET invite_expires = now() - interval '1 minute' WHERE handle = 'admin'")
    first_start.main()
    assert capsys.readouterr().out.count("#invite=") == 1  # nobody came
    sql("""UPDATE staff SET passkeys = '[{"id": "x"}]', invite_expires = NULL WHERE handle = 'admin'""")
    first_start.main()
    assert capsys.readouterr().out == "" and one("SELECT count(*) FROM service_accounts") == 1
