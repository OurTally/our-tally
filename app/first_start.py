"""For a host without a shell: `python -m app.first_start`, as the owner of the database, on every start.
Prints an invitation for the first admin, and makes the scraper's account. An admin does everything else on the site."""
from app.config import settings
from app.db import pool, tx
from app.routes.staff import invite
from app.service_accounts import create


def main() -> None:
    with tx() as c:
        # An invitation that still works stays: a site that sleeps starts again when its link is opened.
        admin = c.execute("SELECT 1 FROM staff WHERE passkeys <> '[]' OR invite_expires > now() LIMIT 1").fetchone()
        account = c.execute("SELECT 1 FROM service_accounts LIMIT 1").fetchone()
    if not account:
        client_id, _ = create("scraper")  # nobody saw this secret. An admin asks for a new one and switches the account on
        with tx() as c:
            c.execute("UPDATE service_accounts SET active = false WHERE client_id = %s", (client_id,))
    if not admin:
        print(f"First admin, once, within 24 hours: {settings.site_url.rstrip('/')}/review#invite={invite('admin', 'admin')}")


if __name__ == "__main__":
    try:
        main()
    finally:
        pool.close()
