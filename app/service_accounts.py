"""Create the scraper's account: `python -m app.service_accounts create NAME`. The secret is shown once."""
import argparse
import secrets

from app.auth import hash_secret
from app.db import audit, pool, tx

SCOPES = ["forms:write", "setup:write"]


def create(name: str) -> tuple[str, str]:
    client_id, secret = f"svc_{secrets.token_hex(8)}", secrets.token_urlsafe(32)
    with tx() as c:
        c.execute(
            "INSERT INTO service_accounts (client_id, name, secret_hash, scopes) VALUES (%s, %s, %s, %s)",
            (client_id, name, hash_secret(secret), SCOPES),
        )
        audit(c, "command line", "service_account_created", {"name": name, "scopes": SCOPES})
    return client_id, secret


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.service_accounts")
    parser.add_argument("command", choices=["create"])
    parser.add_argument("name")
    client_id, secret = create(parser.parse_args().name)
    pool.close()
    print(f"client_id:     {client_id}\nclient_secret: {secret}\nThe secret cannot be shown again.")


if __name__ == "__main__":
    main()
