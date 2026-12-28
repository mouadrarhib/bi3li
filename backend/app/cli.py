import argparse
import getpass
import sys
import warnings

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.auth.schemas import AdminCredentials
from app.auth.service import DuplicateEmailError, create_admin
from app.db.session import get_session_factory


def run_create_admin() -> int:
    try:
        full_name = input("Full name: ")
        email = input("Email: ")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Password: ")
            confirmation = getpass.getpass("Confirm password: ")
    except getpass.GetPassWarning:
        print(
            "Cannot hide password input. Run this command in a terminal.",
            file=sys.stderr,
        )
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nAdmin creation cancelled.", file=sys.stderr)
        return 1

    if password != confirmation:
        print("Passwords do not match.", file=sys.stderr)
        return 1

    try:
        credentials = AdminCredentials(
            full_name=full_name, email=email, password=password
        )
    except ValidationError as error:
        for detail in error.errors(
            include_input=False, include_context=False, include_url=False
        ):
            print(f"{detail['loc'][0]}: {detail['msg']}", file=sys.stderr)
        return 1

    try:
        session_factory = get_session_factory()
        with session_factory() as db:
            create_admin(db, credentials)
    except DuplicateEmailError:
        print("An account with that email already exists.", file=sys.stderr)
        return 1
    except (SQLAlchemyError, ValidationError):
        print(
            "Could not create the admin. Check database settings and apply migrations.",
            file=sys.stderr,
        )
        return 1

    print("Admin created.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Bi3Li local administration")
    parser.add_argument("command", choices=["create-admin"])
    parser.parse_args()
    return run_create_admin()


if __name__ == "__main__":
    sys.exit(main())
