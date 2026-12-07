"""Recover the fallback administrator account from the command line."""

import argparse
import sys
from getpass import GetPassWarning, getpass
from pathlib import Path
from warnings import catch_warnings, simplefilter

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from . import PROJECT_DIR
from .accounts import AccountNotFound, Accounts, EmailTaken
from .database import configured_database, open_database
from .models import PASSWORD_REQUIREMENTS, AdminRecovery


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Reset the Hockey Planner admin account credentials."
    )
    parser.add_argument("--email", required=True, help="New email address for the admin account.")
    parser.add_argument("--data-file", type=Path, help="Use this SQLite database.")
    options = parser.parse_args()

    try:
        with catch_warnings():
            simplefilter("error", GetPassWarning)
            password = getpass("New admin password: ")
            confirmation = getpass("Confirm new admin password: ")
    except EOFError, GetPassWarning, KeyboardInterrupt:
        parser.exit(1, "Password entry requires a secure interactive terminal.\n")
    if password != confirmation:
        parser.error("The passwords do not match.")
    try:
        changes = AdminRecovery(email=options.email, password=password)
    except ValidationError:
        parser.error(
            f"Provide a valid email address and a strong password. {PASSWORD_REQUIREMENTS}"
        )

    try:
        target = (
            options.data_file
            or configured_database()
            or PROJECT_DIR / "data" / "hockeyplanner.sqlite3"
        )
        Accounts(open_database(target)).reset_admin_credentials(changes)
    except AccountNotFound:
        parser.exit(1, "The admin account was not found.\n")
    except EmailTaken:
        parser.exit(1, "That email address is already in use.\n")
    except OSError, SQLAlchemyError, ValueError:
        parser.exit(1, "Could not update the admin account in the configured database.\n")
    print("Admin credentials updated. Previous sessions and recovery links were revoked.")


if __name__ == "__main__":
    sys.exit(main())
