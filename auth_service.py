"""Authentication, password security, Driver assignments, and user management.

Uses Werkzeug password hashing and the existing SQLite helpers in
``database.py``. Never returns ``password_hash`` in public user records.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import sqlite3

from werkzeug.security import check_password_hash, generate_password_hash

from database import execute_query, fetch_all, fetch_one, init_db

ROLE_ADMIN = "admin"
ROLE_FLEET_MANAGER = "fleet_manager"
ROLE_DRIVER = "driver"
VALID_ROLES = (ROLE_ADMIN, ROLE_FLEET_MANAGER, ROLE_DRIVER)
ASSIGNABLE_ROLES = (ROLE_FLEET_MANAGER, ROLE_DRIVER)

MIN_PASSWORD_LENGTH = 8
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_PUBLIC_USER_SELECT = """
    SELECT u.id, u.full_name, u.email, u.role, u.assigned_vehicle_id,
           v.vehicle_model AS assigned_vehicle_model,
           u.created_at, u.is_active, u.profile_photo
    FROM users u
    LEFT JOIN vehicles v ON u.assigned_vehicle_id = v.vehicle_id
"""


class DuplicateEmailError(ValueError):
    """Raised when attempting to register an email address that already exists."""


class ForbiddenRoleError(ValueError):
    """Raised when a caller attempts to assign or modify a restricted role."""


class VehicleAssignmentError(ValueError):
    """Raised when a vehicle assignment violates uniqueness or existence rules."""


def normalize_email(email: object) -> str:
    """Strip whitespace and lowercase an email address."""
    if not isinstance(email, str):
        return ""
    return email.strip().lower()


def validate_full_name(full_name: object) -> str:
    """Validate and clean a user's full name."""
    if not isinstance(full_name, str):
        raise ValueError("Full name is required.")
    cleaned = " ".join(full_name.strip().split())
    if len(cleaned) < 2:
        raise ValueError("Full name must be at least 2 characters long.")
    if len(cleaned) > 120:
        raise ValueError("Full name must be 120 characters or fewer.")
    return cleaned


def validate_email(email: object) -> str:
    """Validate and normalize an email address."""
    normalized = normalize_email(email)
    if not normalized or len(normalized) > 254 or not EMAIL_PATTERN.match(normalized):
        raise ValueError("Please enter a valid email address.")
    return normalized


def validate_password(password: object) -> str:
    """Validate password strength for new accounts."""
    if not isinstance(password, str):
        raise ValueError("Password is required.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if not any(ch.isupper() for ch in password):
        raise ValueError("Password must include at least one uppercase letter.")
    if not any(ch.islower() for ch in password):
        raise ValueError("Password must include at least one lowercase letter.")
    if not any(ch.isdigit() for ch in password):
        raise ValueError("Password must include at least one number.")
    if not any(not ch.isalnum() for ch in password):
        raise ValueError("Password must include at least one special character.")
    return password


def role_label(role: str) -> str:
    """Convert an internal role code into a display label."""
    normalized = str(role or "").strip().lower()
    if normalized == ROLE_ADMIN:
        return "Admin"
    if normalized == ROLE_FLEET_MANAGER:
        return "Fleet Manager"
    return "Driver"


def _validate_assignable_vehicle(
    vehicle_id: object,
    exclude_user_id: int | None = None,
) -> str | None:
    """Validate that vehicle exists and is not already assigned to another active Driver."""
    if vehicle_id is None:
        return None
    if not isinstance(vehicle_id, str):
        raise ValueError("assigned_vehicle_id must be a string or null.")
    cleaned = vehicle_id.strip()
    if not cleaned:
        return None

    vehicle_row = fetch_one(
        "SELECT vehicle_id FROM vehicles WHERE vehicle_id = ?",
        (cleaned,),
    )
    if vehicle_row is None:
        raise VehicleAssignmentError(f"Vehicle '{cleaned}' does not exist.")

    if exclude_user_id is not None:
        conflict = fetch_one(
            """
            SELECT id, full_name FROM users
            WHERE role = ? AND is_active = 1
              AND assigned_vehicle_id = ?
              AND id != ?
            """,
            (ROLE_DRIVER, cleaned, exclude_user_id),
        )
    else:
        conflict = fetch_one(
            """
            SELECT id, full_name FROM users
            WHERE role = ? AND is_active = 1
              AND assigned_vehicle_id = ?
            """,
            (ROLE_DRIVER, cleaned),
        )

    if conflict is not None:
        raise VehicleAssignmentError(
            f"Vehicle '{cleaned}' is already assigned to active Driver '{conflict['full_name']}'."
        )
    return cleaned


def create_user(
    full_name: str,
    email: str,
    password: str,
    role: str = ROLE_DRIVER,
    assigned_vehicle_id: str | None = None,
    allow_admin: bool = False,
    allow_elevated_roles: bool = False,
) -> dict:
    """Create a new user with a hashed password and return public user fields.

    Public signup must call this with ``role='driver'`` and default flags so
    neither Admin nor Fleet Manager accounts can be self-registered.
    """
    cleaned_name = validate_full_name(full_name)
    cleaned_email = validate_email(email)
    validated_password = validate_password(password)

    cleaned_role = str(role or "").strip().lower()
    if cleaned_role not in VALID_ROLES:
        raise ValueError("Invalid role selected.")
    if cleaned_role == ROLE_ADMIN and not allow_admin:
        raise ForbiddenRoleError(
            "Admin accounts cannot be created through signup or standard user management."
        )
    if cleaned_role == ROLE_FLEET_MANAGER and not (allow_admin or allow_elevated_roles):
        raise ForbiddenRoleError(
            "Public signup only creates Driver accounts. An Administrator must assign elevated roles."
        )

    existing = fetch_one(
        "SELECT id FROM users WHERE LOWER(email) = LOWER(?)",
        (cleaned_email,),
    )
    if existing is not None:
        raise DuplicateEmailError("An account with this email address already exists.")

    cleaned_vehicle = None
    if cleaned_role == ROLE_DRIVER and assigned_vehicle_id:
        cleaned_vehicle = _validate_assignable_vehicle(assigned_vehicle_id)

    password_hash = generate_password_hash(validated_password)

    try:
        user_id = execute_query(
            """
            INSERT INTO users (
                full_name, email, password_hash, role, assigned_vehicle_id, is_active
            ) VALUES (?, ?, ?, ?, ?, 1)
            """,
            (cleaned_name, cleaned_email, password_hash, cleaned_role, cleaned_vehicle),
        )
    except sqlite3.Error as exc:
        msg = str(exc)
        if "UNIQUE constraint failed" in msg and "email" in msg.lower():
            raise DuplicateEmailError("An account with this email address already exists.") from exc
        if "UNIQUE constraint failed" in msg and "assigned_vehicle_id" in msg.lower():
            raise VehicleAssignmentError("That vehicle is already assigned to another active Driver.") from exc
        raise

    created = get_user_by_id(user_id)
    if created is None:
        raise sqlite3.Error("User was created but could not be loaded.")
    _sync_user_to_dynamodb(user_id)
    return created


def authenticate_user(email: object, password: object) -> tuple[dict | None, str | None]:
    """Verify credentials and return ``(public_user, None)`` or ``(None, error)``."""
    cleaned_email = normalize_email(email)
    if not cleaned_email or not isinstance(password, str) or not password:
        return None, "Email and password are required."

    row = fetch_one(
        """
        SELECT u.id, u.full_name, u.email, u.password_hash, u.role,
               u.assigned_vehicle_id, v.vehicle_model AS assigned_vehicle_model,
               u.created_at, u.is_active, u.profile_photo
        FROM users u
        LEFT JOIN vehicles v ON u.assigned_vehicle_id = v.vehicle_id
        WHERE LOWER(u.email) = LOWER(?)
        """,
        (cleaned_email,),
    )
    if row is None or not check_password_hash(row["password_hash"], password):
        return None, "Invalid email or password."

    if int(row["is_active"]) != 1:
        return None, "Your account is deactivated. Please contact an administrator."

    _sync_user_to_dynamodb(int(row["id"]), record_login=True)
    return _sanitize_user_row(row), None


def get_user_by_id(user_id: int) -> dict | None:
    """Return a user's public fields by ID, never including password_hash."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1:
        return None

    row = fetch_one(
        f"""
        {_PUBLIC_USER_SELECT}
        WHERE u.id = ?
        """,
        (user_id,),
    )
    if row is None:
        return None
    return _sanitize_user_row(row)


def list_users() -> list[dict]:
    """Return all registered users (public fields only), newest first."""
    rows = fetch_all(
        f"""
        {_PUBLIC_USER_SELECT}
        ORDER BY u.created_at DESC, u.id DESC
        """
    )
    return [_sanitize_user_row(row) for row in rows]


def assign_vehicle_to_driver(
    user_id: int,
    vehicle_id: str | None,
) -> dict:
    """Assign, reassign, or unassign a single vehicle on a Driver account."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1:
        raise ValueError("Invalid user ID.")

    existing = get_user_by_id(user_id)
    if existing is None:
        raise LookupError(f"User #{user_id} was not found.")
    if existing["role"] != ROLE_DRIVER:
        raise ForbiddenRoleError("Vehicles can only be assigned to Driver accounts.")

    cleaned_vehicle = None
    if vehicle_id is not None and str(vehicle_id).strip():
        if existing["is_active"]:
            cleaned_vehicle = _validate_assignable_vehicle(vehicle_id, exclude_user_id=user_id)
        else:
            # Inactive driver may store a vehicle only if it exists.
            candidate = str(vehicle_id).strip()
            if fetch_one("SELECT vehicle_id FROM vehicles WHERE vehicle_id = ?", (candidate,)) is None:
                raise VehicleAssignmentError(f"Vehicle '{candidate}' does not exist.")
            cleaned_vehicle = candidate

    try:
        execute_query(
            "UPDATE users SET assigned_vehicle_id = ? WHERE id = ?",
            (cleaned_vehicle, user_id),
        )
    except sqlite3.Error as exc:
        if "UNIQUE constraint failed" in str(exc):
            raise VehicleAssignmentError("That vehicle is already assigned to another active Driver.") from exc
        raise

    updated = get_user_by_id(user_id)
    if updated is None:
        raise sqlite3.Error("Updated user could not be loaded.")
    _sync_user_to_dynamodb(user_id)
    return updated


def set_user_active_status(
    user_id: int,
    is_active: bool,
    acting_user_id: int | None = None,
) -> dict:
    """Activate or deactivate a non-admin account."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1:
        raise ValueError("Invalid user ID.")
    if not isinstance(is_active, bool):
        raise ValueError("is_active must be a boolean.")
    if acting_user_id is not None and user_id == acting_user_id:
        raise ForbiddenRoleError("You cannot change the active status of your own account.")

    existing = get_user_by_id(user_id)
    if existing is None:
        raise LookupError(f"User #{user_id} was not found.")
    if existing["role"] == ROLE_ADMIN:
        raise ForbiddenRoleError("Admin accounts cannot be deactivated here.")

    if is_active and existing["role"] == ROLE_DRIVER and existing["assigned_vehicle_id"]:
        _validate_assignable_vehicle(existing["assigned_vehicle_id"], exclude_user_id=user_id)

    try:
        execute_query(
            "UPDATE users SET is_active = ? WHERE id = ?",
            (1 if is_active else 0, user_id),
        )
    except sqlite3.Error as exc:
        if "UNIQUE constraint failed" in str(exc):
            raise VehicleAssignmentError(
                "Cannot reactivate Driver: their assigned vehicle is now assigned to another active Driver."
            ) from exc
        raise

    updated = get_user_by_id(user_id)
    if updated is None:
        raise sqlite3.Error("Updated user could not be loaded.")
    _sync_user_to_dynamodb(user_id)
    return updated


def set_user_role(
    user_id: int,
    new_role: str,
    acting_user_id: int | None = None,
) -> dict:
    """Assign Fleet Manager or Driver role to a non-admin account."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1:
        raise ValueError("Invalid user ID.")
    if acting_user_id is not None and user_id == acting_user_id:
        raise ForbiddenRoleError("You cannot change your own role.")

    cleaned_role = str(new_role or "").strip().lower()
    if cleaned_role == ROLE_ADMIN:
        raise ForbiddenRoleError("Cannot assign the Admin role through user management.")
    if cleaned_role not in ASSIGNABLE_ROLES:
        raise ValueError("Role must be 'fleet_manager' or 'driver'.")

    existing = get_user_by_id(user_id)
    if existing is None:
        raise LookupError(f"User #{user_id} was not found.")
    if existing["role"] == ROLE_ADMIN:
        raise ForbiddenRoleError("Admin accounts cannot be modified here.")

    # Clear assignment whenever switching to Fleet Manager so the vehicle is freed.
    next_vehicle = None if cleaned_role == ROLE_FLEET_MANAGER else existing["assigned_vehicle_id"]
    execute_query(
        "UPDATE users SET role = ?, assigned_vehicle_id = ? WHERE id = ?",
        (cleaned_role, next_vehicle, user_id),
    )

    updated = get_user_by_id(user_id)
    if updated is None:
        raise sqlite3.Error("Updated user could not be loaded.")
    _sync_user_to_dynamodb(user_id)
    return updated


def update_user_profile(
    user_id: int,
    full_name: str,
    email: str,
) -> dict:
    """Update a user's full name and email (preserving password, role, and assignment)."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1:
        raise ValueError("Invalid user ID.")
    cleaned_name = validate_full_name(full_name)
    cleaned_email = validate_email(email)

    existing = get_user_by_id(user_id)
    if existing is None:
        raise LookupError(f"User #{user_id} was not found.")

    dup = fetch_one(
        "SELECT id FROM users WHERE LOWER(email) = LOWER(?) AND id != ?",
        (cleaned_email, user_id),
    )
    if dup is not None:
        raise DuplicateEmailError("Another account already uses this email address.")

    execute_query(
        "UPDATE users SET full_name = ?, email = ? WHERE id = ?",
        (cleaned_name, cleaned_email, user_id),
    )
    updated = get_user_by_id(user_id)
    if updated is None:
        raise sqlite3.Error("Updated user could not be loaded.")
    _sync_user_to_dynamodb(user_id)
    return updated


def update_user_full_name(user_id: int, full_name: str) -> dict:
    """Update only a user's display name (leaves email, role, password, and vehicle intact)."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1:
        raise ValueError("Invalid user ID.")
    cleaned_name = validate_full_name(full_name)

    existing = get_user_by_id(user_id)
    if existing is None:
        raise LookupError(f"User #{user_id} was not found.")

    execute_query(
        "UPDATE users SET full_name = ? WHERE id = ?",
        (cleaned_name, user_id),
    )
    updated = get_user_by_id(user_id)
    if updated is None:
        raise sqlite3.Error("Updated user could not be loaded.")
    _sync_user_to_dynamodb(user_id)
    return updated


def update_user_photo(
    user_id: int,
    photo_filename: str | None,
) -> tuple[dict, str | None]:
    """Set or clear a user's profile photo filename and return ``(user, previous_filename)``."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1:
        raise ValueError("Invalid user ID.")

    existing = get_user_by_id(user_id)
    if existing is None:
        raise LookupError(f"User #{user_id} was not found.")

    previous = existing.get("profile_photo")
    cleaned_photo = photo_filename.strip() if isinstance(photo_filename, str) and photo_filename.strip() else None

    execute_query(
        "UPDATE users SET profile_photo = ? WHERE id = ?",
        (cleaned_photo, user_id),
    )
    updated = get_user_by_id(user_id)
    if updated is None:
        raise sqlite3.Error("Updated user could not be loaded.")
    _sync_user_to_dynamodb(user_id)
    return updated, previous


def change_user_password(
    user_id: int,
    current_password: str,
    new_password: str,
    confirm_password: str,
) -> dict:
    """Verify the current password and securely update a user's password hash."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1:
        raise ValueError("Invalid user ID.")
    if not isinstance(current_password, str) or not current_password:
        raise ValueError("Current password is required.")
    if not isinstance(new_password, str) or not new_password:
        raise ValueError("New password is required.")
    if new_password != confirm_password:
        raise ValueError("New password and confirm password do not match.")

    row = fetch_one(
        "SELECT id, password_hash, is_active FROM users WHERE id = ?",
        (user_id,),
    )
    if row is None:
        raise LookupError(f"User #{user_id} was not found.")
    if int(row["is_active"]) != 1:
        raise ValueError("Deactivated accounts cannot change their password.")
    if not check_password_hash(row["password_hash"], current_password):
        raise ValueError("Current password is incorrect.")

    validated = validate_password(new_password)
    if check_password_hash(row["password_hash"], validated):
        raise ValueError("New password must be different from your current password.")

    new_hash = generate_password_hash(validated)
    execute_query(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (new_hash, user_id),
    )
    updated = get_user_by_id(user_id)
    if updated is None:
        raise sqlite3.Error("Updated user could not be loaded.")
    _sync_user_to_dynamodb(user_id)
    return updated


def create_admin_from_env() -> dict | None:
    """Create an initial admin account from environment variables if all are set."""
    full_name = os.environ.get("ADMIN_FULL_NAME", "").strip()
    email = os.environ.get("ADMIN_EMAIL", "").strip()
    password = os.environ.get("ADMIN_PASSWORD", "")

    if not full_name or not email or not password:
        raise ValueError(
            "ADMIN_FULL_NAME, ADMIN_EMAIL, and ADMIN_PASSWORD environment variables are all required."
        )

    return create_user(
        full_name=full_name,
        email=email,
        password=password,
        role=ROLE_ADMIN,
        allow_admin=True,
    )


def _sync_user_to_dynamodb(user_id: int, record_login: bool = False) -> None:
    """Mirror a SQLite user row (with password_hash) into DynamoDB when AWS_MODE=aws."""
    import dynamodb

    if not dynamodb.is_enabled():
        return
    try:
        row = fetch_one(
            """
            SELECT u.id, u.full_name, u.email, u.password_hash, u.role,
                   u.assigned_vehicle_id, u.profile_photo, u.created_at, u.is_active
            FROM users u
            WHERE u.id = ?
            """,
            (user_id,),
        )
        if row is not None:
            dynamodb.sync_user_safe(dict(row), record_login=record_login)
    except Exception:
        pass


def _sanitize_user_row(row: sqlite3.Row) -> dict:
    """Convert a DB user row into a safe public dict without password_hash."""
    email = str(row["email"] or "")
    username = email.split("@", 1)[0] if "@" in email else email
    row_keys = set(row.keys())
    photo = row["profile_photo"] if "profile_photo" in row_keys else None
    photo_name = str(photo).strip() if photo else None
    return {
        "id": int(row["id"]),
        "full_name": row["full_name"],
        "email": email,
        "username": username,
        "role": row["role"],
        "role_label": role_label(row["role"]),
        "assigned_vehicle_id": row["assigned_vehicle_id"],
        "assigned_vehicle_model": row["assigned_vehicle_model"],
        "created_at": row["created_at"],
        "is_active": bool(int(row["is_active"])),
        "profile_photo": photo_name,
        "profile_photo_url": f"/static/uploads/avatars/{photo_name}" if photo_name else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Fleet platform admin account management.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    admin_parser = subparsers.add_parser(
        "create-admin",
        help="Securely create an Admin user account (never uses hardcoded credentials).",
    )
    admin_parser.add_argument("--name", help="Admin full name.")
    admin_parser.add_argument("--email", help="Admin email address.")
    admin_parser.add_argument(
        "--from-env",
        action="store_true",
        help="Read ADMIN_FULL_NAME, ADMIN_EMAIL, and ADMIN_PASSWORD from environment variables.",
    )

    args = parser.parse_args()
    init_db()

    if args.command == "create-admin":
        try:
            if args.from_env:
                user = create_admin_from_env()
            else:
                name = args.name or input("Admin full name: ").strip()
                email = args.email or input("Admin email: ").strip()
                password = os.environ.get("ADMIN_PASSWORD") or getpass.getpass("Admin password: ")
                confirm = os.environ.get("ADMIN_PASSWORD") or getpass.getpass("Confirm password: ")
                if password != confirm:
                    raise ValueError("Passwords do not match.")
                user = create_user(
                    full_name=name,
                    email=email,
                    password=password,
                    role=ROLE_ADMIN,
                    allow_admin=True,
                )
            print(f"Created Admin account: {user['full_name']} <{user['email']}> (id={user['id']})")
        except (ValueError, sqlite3.Error) as exc:
            print(f"Error: {exc}")
            raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
