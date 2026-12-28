"""Invite a reviewer or admin: python -m app.staff_cli invite HANDLE ROLE
Prints a link that works once, for 24 hours. Inviting someone again replaces their passkey when they accept."""
import argparse

from app.config import settings
from app.db import pool
from app.routes.staff import invite


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.staff_cli")
    command = parser.add_subparsers(dest="command", required=True).add_parser("invite")
    command.add_argument("handle")
    command.add_argument("role", choices=["reviewer", "admin"])
    args = parser.parse_args()
    # The token comes after the # so it never reaches a server log.
    print(f"{settings.site_url.rstrip('/')}/review#invite={invite(args.handle, args.role)}")
    pool.close()


if __name__ == "__main__":
    main()
