"""CLI command for explicit, transactional initial Owner and Organization bootstrap."""

import argparse
import getpass
import logging
import os
import sys

from app.core.config import get_settings
from app.db.session import create_db_engine, create_session_factory
from app.services.auth_service import BootstrapError, bootstrap_initial_owner

logger = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bootstrap the initial AEGIS Organization and Owner account.",
    )
    parser.add_argument("--org-name", required=True, help="Initial organization display name")
    parser.add_argument("--org-slug", required=True, help="Initial organization URL slug")
    parser.add_argument("--email", required=True, help="Owner account email")
    parser.add_argument("--full-name", required=True, help="Owner display name")
    parser.add_argument(
        "--password-env",
        default="AEGIS_BOOTSTRAP_PASSWORD",
        help="Environment variable holding owner password (prompts securely if unset)",
    )
    args = parser.parse_args(argv)

    password = os.environ.get(args.password_env, "")
    if not password:
        if not sys.stdin.isatty():
            print(
                f"Error: {args.password_env} must be set in non-interactive mode.",
                file=sys.stderr,
            )
            return 2
        password = getpass.getpass("Owner password: ")

    engine = create_db_engine(get_settings())
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as db:
            try:
                org, user, _ = bootstrap_initial_owner(
                    db,
                    organization_name=args.org_name,
                    organization_slug=args.org_slug,
                    owner_email=args.email,
                    owner_full_name=args.full_name,
                    owner_password=password,
                )
            except (BootstrapError, ValueError) as exc:
                print(f"Bootstrap failed: {exc}", file=sys.stderr)
                return 1
    finally:
        engine.dispose()

    print(
        f"Bootstrapped organization '{org.slug}' ({org.id}) "
        f"with owner '{user.email}' ({user.id})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
