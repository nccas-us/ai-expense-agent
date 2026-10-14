"""Operator commands (ADR-020).

    python -m app.cli bootstrap-admin --org-name "Acme Inc" --email admin@acme.com --name "Ada"

creates the organization (or uses --org-id) and its first admin, and prints a one-time
invitation link. Give it to that person; it is the only copy."""

import argparse
import sys
import uuid

from app.config import Settings
from app.domain.errors import DomainError
from app.persistence.db import create_db_engine, create_session_factory
from app.services.users import bootstrap_admin


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    bootstrap = commands.add_parser("bootstrap-admin", help="Create an organization's first admin")
    bootstrap.add_argument("--org-name", required=True)
    bootstrap.add_argument("--org-id", type=uuid.UUID, help="Existing organization ID to use")
    bootstrap.add_argument("--email", required=True)
    bootstrap.add_argument("--name", required=True, help="The admin's display name")
    args = parser.parse_args(argv)

    settings = Settings()
    engine = create_db_engine(settings.database_url.get_secret_value())
    try:
        with create_session_factory(engine)() as session:
            issued = bootstrap_admin(
                session,
                settings,
                organization_name=args.org_name,
                email=args.email,
                display_name=args.name,
                organization_id=args.org_id,
            )
    except DomainError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    print(f"Invited {issued.user.email} as {', '.join(issued.user.roles)}.")
    print(f"Invitation link (one-time, expires {issued.expires_at:%Y-%m-%d %H:%M} UTC):")
    print(issued.url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
