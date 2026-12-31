import argparse
import getpass
import sys
import warnings

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.auth.schemas import AdminCredentials, NormalizedEmail
from app.auth.service import DuplicateEmailError, create_admin
from app.core.config import WhatsAppSettings
from app.db.session import get_session_factory
from app.whatsapp.client import WhatsAppAPIError, WhatsAppCloudClient
from app.whatsapp.service import WhatsAppAssociationError, associate_account, check_connection


def run_create_admin(*, is_admin: bool = True) -> int:
    role = "Admin" if is_admin else "Salesperson"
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
        print(f"\n{role} creation cancelled.", file=sys.stderr)
        return 1

    if password != confirmation:
        print("Passwords do not match.", file=sys.stderr)
        return 1

    try:
        credentials = AdminCredentials(full_name=full_name, email=email, password=password)
    except ValidationError as error:
        for detail in error.errors(include_input=False, include_context=False, include_url=False):
            print(f"{detail['loc'][0]}: {detail['msg']}", file=sys.stderr)
        return 1

    try:
        session_factory = get_session_factory()
        with session_factory() as db:
            create_admin(db, credentials, is_admin=is_admin)
    except DuplicateEmailError:
        print("An account with that email already exists.", file=sys.stderr)
        return 1
    except (SQLAlchemyError, ValidationError):
        print(
            f"Could not create the {role.lower()}. Check database settings and apply migrations.",
            file=sys.stderr,
        )
        return 1

    print(f"{role} created.")
    return 0


def load_whatsapp_settings() -> WhatsAppSettings | None:
    try:
        return WhatsAppSettings()
    except ValidationError as error:
        print("WhatsApp configuration is invalid:", file=sys.stderr)
        for detail in error.errors(include_input=False, include_context=False, include_url=False):
            print(f"  META_{detail['loc'][0].upper()}: {detail['msg']}", file=sys.stderr)
        return None


def verify_whatsapp_connection(settings: WhatsAppSettings) -> bool:
    try:
        with WhatsAppCloudClient(settings) as client:
            mismatch = check_connection(settings, client)
    except WhatsAppAPIError as error:
        print(f"WhatsApp connection check failed: {error}", file=sys.stderr)
        return False

    if mismatch:
        print(f"WhatsApp configuration mismatch: {mismatch}", file=sys.stderr)
        return False
    return True


def run_check_whatsapp() -> int:
    settings = load_whatsapp_settings()
    if settings is None or not verify_whatsapp_connection(settings):
        return 1

    print("WhatsApp connection verified: WABA ID, phone number ID, and display number match.")
    return 0


def run_associate_whatsapp(email: str) -> int:
    try:
        email = TypeAdapter(NormalizedEmail).validate_python(email)
    except ValidationError:
        print("Enter a valid existing user email.", file=sys.stderr)
        return 1

    settings = load_whatsapp_settings()
    if settings is None or not verify_whatsapp_connection(settings):
        return 1

    try:
        confirmation = input(
            f"Associate WhatsApp +{settings.display_number} with {email}? Type yes to confirm: "
        )
    except (EOFError, KeyboardInterrupt):
        confirmation = ""
    if confirmation != "yes":
        print("WhatsApp association cancelled.", file=sys.stderr)
        return 1

    try:
        session_factory = get_session_factory()
        with session_factory() as db:
            associate_account(db, settings, email)
    except WhatsAppAssociationError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (SQLAlchemyError, ValidationError):
        print(
            "Could not associate WhatsApp. Check database settings and migrations.",
            file=sys.stderr,
        )
        return 1

    print("WhatsApp account associated.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Bi3Li local administration")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create-admin")
    commands.add_parser("create-salesperson")
    commands.add_parser("check-whatsapp")
    associate = commands.add_parser("associate-whatsapp")
    associate.add_argument("--email", required=True, help="Email of the existing user")
    args = parser.parse_args()
    if args.command == "create-admin":
        return run_create_admin()
    if args.command == "create-salesperson":
        return run_create_admin(is_admin=False)
    if args.command == "check-whatsapp":
        return run_check_whatsapp()
    return run_associate_whatsapp(args.email)


if __name__ == "__main__":
    sys.exit(main())
