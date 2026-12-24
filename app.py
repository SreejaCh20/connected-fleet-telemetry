"""Flask backend for Connected Fleet Telemetry & Condition-Based Maintenance Platform."""

from __future__ import annotations

import csv
import hmac
import io
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlparse

from flask import (
    Flask,
    Response,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_cors import CORS

import alert_service
import app_aws
import auth_service
import health_calculator
import simulator
from database import execute_query, fetch_all, fetch_one, init_db

_VEHICLE_COLUMNS = (
    "id, vehicle_id, vehicle_model, registration_number, status, "
    "manufacturer, vehicle_type, fuel_type, manufacturing_year, description, created_at"
)

def _load_or_create_secret_key() -> str:
    """Return FLASK_SECRET_KEY or persist a generated key across server restarts."""
    env_key = os.environ.get("FLASK_SECRET_KEY", "").strip()
    if env_key:
        return env_key

    key_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    key_path = os.path.join(key_dir, ".flask_secret_key")
    try:
        if os.path.isfile(key_path):
            with open(key_path, "r", encoding="utf-8") as fh:
                existing = fh.read().strip()
            if len(existing) >= 32:
                return existing
    except OSError:
        pass

    generated = secrets.token_hex(32)
    try:
        os.makedirs(key_dir, exist_ok=True)
        with open(key_path, "w", encoding="utf-8") as fh:
            fh.write(generated)
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
    except OSError:
        pass
    return generated


app = Flask(__name__)
app.config["SECRET_KEY"] = _load_or_create_secret_key()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("FLASK_COOKIE_SECURE", "").lower() in (
    "1",
    "true",
    "yes",
)
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)
CORS(app)

# Initialize SQLite database tables on startup
init_db()


def _row_to_dict(row: sqlite3.Row) -> dict:
    """Convert a sqlite3.Row object into a plain dictionary."""
    return dict(row)


def _get_csrf_token() -> str:
    """Return the active session CSRF token, creating one if absent."""
    token = session.get("csrf_token")
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def _verify_csrf() -> bool:
    """Validate the CSRF token from form data, X-CSRF-Token header, or JSON body."""
    expected = session.get("csrf_token")
    if not isinstance(expected, str) or not expected:
        return False

    provided = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    if not provided and request.is_json:
        body = request.get_json(silent=True)
        if isinstance(body, dict):
            provided = body.get("csrf_token")

    if not isinstance(provided, str) or not provided:
        return False
    return hmac.compare_digest(provided, expected)


def _is_api_request() -> bool:
    return request.path.startswith("/api/")


def _is_safe_redirect(target: str | None) -> bool:
    if not isinstance(target, str) or not target:
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith("/") and not target.startswith("//")


def _post_login_redirect(user: dict, next_url: str | None = None):
    role = user["role"]
    if role == auth_service.ROLE_DRIVER:
        if _is_safe_redirect(next_url) and next_url == "/alerts":
            return redirect(next_url)
        return redirect(url_for("driver_dashboard_page"))
    if _is_safe_redirect(next_url):
        if next_url.startswith("/admin") and role != auth_service.ROLE_ADMIN:
            return redirect(url_for("index"))
        if next_url.startswith("/simulation") and role not in (auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER):
            return redirect(url_for("index"))
        return redirect(next_url)
    return redirect(url_for("index"))


def _login_user_session(user: dict, remember_me: bool = True) -> None:
    """Rotate the session on login to prevent session fixation."""
    session.clear()
    session.permanent = bool(remember_me)
    session["user_id"] = user["id"]
    session["user_role"] = user["role"]
    session["csrf_token"] = secrets.token_urlsafe(32)


def _driver_vehicle_guard(requested_vehicle_id: str):
    """Enforce strict single-vehicle isolation for authenticated Drivers.

    Returns a 403 Response if a Driver requests another vehicle or is unassigned.
    Returns None when access is allowed.
    """
    if g.user is None or g.user["role"] != auth_service.ROLE_DRIVER:
        return None
    assigned_id = g.user.get("assigned_vehicle_id")
    if not assigned_id or requested_vehicle_id != assigned_id:
        if _is_api_request():
            return (
                jsonify(
                    {
                        "error": "Forbidden",
                        "message": "Drivers can only access their own assigned vehicle.",
                    }
                ),
                403,
            )
        return (
            render_template(
                "error.html",
                status_code=403,
                title="Access denied",
                message="You can only view information for your own assigned vehicle.",
            ),
            403,
        )
    return None


@app.before_request
def load_authenticated_user():
    """Load the logged-in user and invalidate sessions for inactive accounts."""
    g.user = None
    if request.endpoint == "static":
        return None
    user_id = session.get("user_id")
    if user_id is None:
        return None

    try:
        parsed_user_id = int(user_id)
    except (TypeError, ValueError):
        session.clear()
        return None

    try:
        user = auth_service.get_user_by_id(parsed_user_id)
    except sqlite3.Error:
        # Preserve the session cookie on transient database errors (e.g. locks)
        # instead of logging the user out and triggering false 401 responses.
        if _is_api_request():
            return (
                jsonify(
                    {
                        "error": "Database unavailable",
                        "message": "Unable to verify your session right now. Please retry.",
                    }
                ),
                503,
            )
        return None

    if user is None or not user["is_active"]:
        session.clear()
        return None

    g.user = user
    session["user_role"] = user["role"]
    return None


@app.context_processor
def inject_auth_context():
    """Expose current_user and csrf_token to all Jinja templates."""
    return {
        "current_user": getattr(g, "user", None),
        "csrf_token": _get_csrf_token(),
    }


def login_required(view):
    """Require an authenticated session for HTML pages and API endpoints."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            if _is_api_request():
                return (
                    jsonify(
                        {
                            "error": "Unauthorized",
                            "message": "Authentication is required to access this resource.",
                        }
                    ),
                    401,
                )
            return redirect(url_for("login_page", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def roles_required(*allowed_roles: str):
    """Restrict access to authenticated users holding one of the allowed roles."""

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                if _is_api_request():
                    return (
                        jsonify(
                            {
                                "error": "Unauthorized",
                                "message": "Authentication is required to access this resource.",
                            }
                        ),
                        401,
                    )
                return redirect(url_for("login_page", next=request.path))

            if g.user["role"] not in allowed_roles:
                if _is_api_request():
                    return (
                        jsonify(
                            {
                                "error": "Forbidden",
                                "message": "You do not have permission to perform this action.",
                            }
                        ),
                        403,
                    )
                return (
                    render_template(
                        "error.html",
                        status_code=403,
                        title="Access denied",
                        message="Your account does not have permission to access this page.",
                    ),
                    403,
                )
            return view(*args, **kwargs)

        return wrapped

    return decorator


def csrf_protect_api():
    """Return a 400 JSON response if an API state-changing request lacks a valid CSRF token."""
    if not _verify_csrf():
        return (
            jsonify(
                {
                    "error": "Invalid CSRF token",
                    "message": "Missing or invalid CSRF token. Refresh the page and try again.",
                }
            ),
            400,
        )
    return None


# ---------------------------------------------------------------------------
# Error Handlers
# ---------------------------------------------------------------------------


@app.errorhandler(400)
def handle_bad_request(error):
    return jsonify({"error": "Bad request", "message": str(error.description)}), 400


@app.errorhandler(403)
def handle_forbidden(_error):
    if _is_api_request():
        return jsonify({"error": "Forbidden", "message": "Access is denied."}), 403
    return (
        render_template(
            "error.html",
            status_code=403,
            title="Access denied",
            message="Your account does not have permission to access this page.",
        ),
        403,
    )


@app.errorhandler(404)
def handle_not_found(_error):
    return jsonify({"error": "Not found", "message": "The requested resource was not found."}), 404


@app.errorhandler(405)
def handle_method_not_allowed(_error):
    return jsonify({"error": "Method not allowed", "message": "HTTP method not allowed for this endpoint."}), 405


@app.errorhandler(500)
def handle_internal_error(_error):
    return jsonify({"error": "Internal server error", "message": "An unexpected error occurred."}), 500


# ---------------------------------------------------------------------------
# Authentication Routes
# ---------------------------------------------------------------------------


@app.route("/login", methods=["GET", "POST"])
def login_page():
    """Render and handle user login."""
    if request.method == "GET":
        if g.user is not None:
            return _post_login_redirect(g.user)
        success_message = None
        if request.args.get("registered") == "1":
            success_message = "Account created successfully. Please sign in."
        elif request.args.get("logged_out") == "1":
            success_message = "You have been signed out."
        return render_template(
            "login.html",
            error=None,
            success=success_message,
            email="",
            next_url=request.args.get("next", ""),
        )

    email = request.form.get("email", "").strip()
    password = request.form.get("password", "")
    next_url = request.form.get("next", "")

    if not _verify_csrf():
        return (
            render_template(
                "login.html",
                error="Your session expired or the security token is invalid. Please try again.",
                success=None,
                email=email,
                next_url=next_url,
            ),
            400,
        )

    try:
        user, error = auth_service.authenticate_user(email, password)
    except sqlite3.Error:
        return (
            render_template(
                "login.html",
                error="Unable to verify credentials right now. Please try again.",
                success=None,
                email=email,
                next_url=next_url,
            ),
            500,
        )

    if user is None:
        return (
            render_template(
                "login.html",
                error=error or "Invalid email or password.",
                success=None,
                email=email,
                next_url=next_url,
            ),
            401,
        )

    remember_me = request.form.get("remember_me") in ("1", "on", "true", "yes")
    _login_user_session(user, remember_me=remember_me)
    return _post_login_redirect(user, next_url)


@app.route("/signup", methods=["GET", "POST"])
def signup_page():
    """Render and handle public Driver registration.

    Public signup always creates a Driver account (unassigned until Admin
    assigns a vehicle). Neither Admin nor Fleet Manager can be self-registered.
    """
    if request.method == "GET":
        if g.user is not None:
            return _post_login_redirect(g.user)
        return render_template("signup.html", error=None, full_name="", email="")

    full_name = request.form.get("full_name", "").strip()
    email = request.form.get("email", "").strip()
    password = request.form.get("password", "")
    confirm_password = request.form.get("confirm_password", "")
    requested_role = request.form.get("role", auth_service.ROLE_DRIVER).strip().lower()

    if not _verify_csrf():
        return (
            render_template(
                "signup.html",
                error="Your session expired or the security token is invalid. Please try again.",
                full_name=full_name,
                email=email,
            ),
            400,
        )

    if requested_role != auth_service.ROLE_DRIVER:
        return (
            render_template(
                "signup.html",
                error="Public signup only creates Driver accounts. Elevated roles must be assigned by an Administrator.",
                full_name=full_name,
                email=email,
            ),
            403,
        )

    if password != confirm_password:
        return (
            render_template(
                "signup.html",
                error="Passwords do not match.",
                full_name=full_name,
                email=email,
            ),
            400,
        )

    try:
        auth_service.create_user(
            full_name=full_name,
            email=email,
            password=password,
            role=auth_service.ROLE_DRIVER,
            assigned_vehicle_id=None,
            allow_admin=False,
            allow_elevated_roles=False,
        )
    except auth_service.DuplicateEmailError as exc:
        return (
            render_template(
                "signup.html",
                error=str(exc),
                full_name=full_name,
                email=email,
            ),
            409,
        )
    except auth_service.ForbiddenRoleError as exc:
        return (
            render_template(
                "signup.html",
                error=str(exc),
                full_name=full_name,
                email=email,
            ),
            403,
        )
    except ValueError as exc:
        return (
            render_template(
                "signup.html",
                error=str(exc),
                full_name=full_name,
                email=email,
            ),
            400,
        )
    except sqlite3.Error:
        return (
            render_template(
                "signup.html",
                error="Unable to create your account right now. Please try again.",
                full_name=full_name,
                email=email,
            ),
            500,
        )

    return redirect(url_for("login_page", registered="1"))


@app.route("/logout", methods=["POST"])
def logout():
    """Clear the authenticated session and redirect to the login page."""
    if not _verify_csrf():
        return (
            render_template(
                "error.html",
                status_code=400,
                title="Invalid request",
                message="Missing or invalid CSRF token. Please refresh and try logging out again.",
            ),
            400,
        )
    session.clear()
    return redirect(url_for("login_page", logged_out="1"))


# ---------------------------------------------------------------------------
# Page Routes
# ---------------------------------------------------------------------------


@app.route("/", methods=["GET"])
def index():
    """Render the public landing page when signed out, or the role dashboard when authenticated."""
    if g.user is None:
        return render_template("landing.html")
    if g.user["role"] == auth_service.ROLE_DRIVER:
        return redirect(url_for("driver_dashboard_page"))
    return render_template("index.html")


@app.route("/driver", methods=["GET"])
@roles_required(auth_service.ROLE_DRIVER)
def driver_dashboard_page():
    """Render the dedicated My Vehicle dashboard for the logged-in Driver."""
    return render_template("driver_dashboard.html")


@app.route("/vehicles", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def vehicles_page():
    """Render the vehicle registration and roster page."""
    return render_template("vehicles.html")


@app.route("/vehicles/add", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def add_vehicle_page():
    """Render the full multi-field Add Vehicle page."""
    return render_template("vehicle_add.html")


@app.route("/vehicles/<string:vehicle_id>", methods=["GET"])
@login_required
def vehicle_detail_page(vehicle_id: str):
    """Render individual vehicle details (Drivers strictly limited to assigned vehicle)."""
    cleaned_id = vehicle_id.strip()
    if not cleaned_id:
        return redirect(url_for("vehicles_page"))
    guard = _driver_vehicle_guard(cleaned_id)
    if guard is not None:
        return guard
    return render_template("vehicle_detail.html", vehicle_id=cleaned_id)


@app.route("/alerts", methods=["GET"])
@login_required
def alerts_page():
    """Render alerts management (Drivers only see alerts for their assigned vehicle)."""
    return render_template("alerts.html")


@app.route("/reports", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def reports_page():
    """Render the reports and CSV export page."""
    return render_template("reports.html")


@app.route("/simulation", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def simulation_page():
    """Render the simulation management page."""
    return render_template("simulation.html")


@app.route("/admin/users", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN)
def admin_users_page():
    """Render the admin-only user management dashboard."""
    return render_template("admin_users.html")


@app.route("/profile", methods=["GET"])
@login_required
def profile_page():
    """Render the logged-in user's own My Profile page."""
    return render_template("profile.html")


# ---------------------------------------------------------------------------
# Logged-in User Profile API Routes (strictly scoped to g.user["id"])
# ---------------------------------------------------------------------------

AVATAR_UPLOAD_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "static", "uploads", "avatars"
)
ALLOWED_AVATAR_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_AVATAR_BYTES = 2 * 1024 * 1024  # 2 MB


def _detect_avatar_extension(data: bytes) -> str | None:
    """Validate uploaded image magic bytes and return a safe file extension."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _remove_avatar_file(filename: str | None) -> None:
    """Safely delete a previously stored avatar file inside AVATAR_UPLOAD_DIR."""
    if not filename:
        return
    safe_name = os.path.basename(str(filename).strip())
    if not safe_name or safe_name != str(filename).strip():
        return
    base_dir = os.path.realpath(AVATAR_UPLOAD_DIR)
    target = os.path.realpath(os.path.join(base_dir, safe_name))
    if not target.startswith(base_dir + os.sep):
        return
    try:
        if os.path.isfile(target):
            os.remove(target)
    except OSError:
        pass


@app.route("/api/profile", methods=["GET"])
@login_required
def get_my_profile():
    """Return the authenticated user's own profile record (never exposes password hash)."""
    return jsonify({"user": g.user}), 200


@app.route("/api/profile", methods=["POST"])
@login_required
def update_my_profile():
    """Allow the logged-in user to update only their own full name."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return (
            jsonify({"error": "Invalid request", "message": "Request body must be valid JSON."}),
            400,
        )

    try:
        updated = auth_service.update_user_full_name(
            g.user["id"],
            payload.get("full_name", ""),
        )
        g.user = updated
        return jsonify({"message": "Profile updated successfully.", "user": updated}), 200
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except LookupError as exc:
        return jsonify({"error": "Not found", "message": str(exc)}), 404
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/profile/photo", methods=["POST"])
@login_required
def upload_my_profile_photo():
    """Upload and validate a profile photo for the logged-in user only."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error

    upload = request.files.get("photo")
    if upload is None or not upload.filename:
        return (
            jsonify({"error": "Validation error", "message": "Please choose an image file to upload."}),
            400,
        )

    _, raw_ext = os.path.splitext(upload.filename)
    if raw_ext.lower() not in ALLOWED_AVATAR_EXTENSIONS:
        return (
            jsonify(
                {
                    "error": "Validation error",
                    "message": "Only PNG, JPG, JPEG, and WEBP images are supported.",
                }
            ),
            400,
        )

    data = upload.read(MAX_AVATAR_BYTES + 1)
    if not data:
        return (
            jsonify({"error": "Validation error", "message": "The uploaded file is empty."}),
            400,
        )
    if len(data) > MAX_AVATAR_BYTES:
        return (
            jsonify({"error": "Validation error", "message": "Profile photo must be 2 MB or smaller."}),
            400,
        )

    safe_ext = _detect_avatar_extension(data)
    if safe_ext is None:
        return (
            jsonify(
                {
                    "error": "Validation error",
                    "message": "Uploaded file is not a valid PNG, JPEG, or WEBP image.",
                }
            ),
            400,
        )

    filename = f"{secrets.token_hex(16)}{safe_ext}"
    try:
        os.makedirs(AVATAR_UPLOAD_DIR, exist_ok=True)
        dest_path = os.path.join(AVATAR_UPLOAD_DIR, filename)
        with open(dest_path, "wb") as fh:
            fh.write(data)
    except OSError:
        return (
            jsonify({"error": "Upload error", "message": "Could not save profile photo right now."}),
            500,
        )

    try:
        updated, previous_photo = auth_service.update_user_photo(g.user["id"], filename)
    except (ValueError, LookupError, sqlite3.Error) as exc:
        _remove_avatar_file(filename)
        status_code = 500 if isinstance(exc, sqlite3.Error) else 400
        return jsonify({"error": "Database error" if status_code == 500 else "Validation error", "message": str(exc)}), status_code

    if previous_photo and previous_photo != filename:
        _remove_avatar_file(previous_photo)
    g.user = updated
    return jsonify({"message": "Profile photo updated successfully.", "user": updated}), 200


@app.route("/api/profile/photo", methods=["DELETE"])
@login_required
def delete_my_profile_photo():
    """Remove the logged-in user's own profile photo."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error

    try:
        updated, previous_photo = auth_service.update_user_photo(g.user["id"], None)
        _remove_avatar_file(previous_photo)
        g.user = updated
        return jsonify({"message": "Profile photo removed.", "user": updated}), 200
    except (ValueError, LookupError) as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/profile/password", methods=["POST"])
@login_required
def change_my_password():
    """Verify current password and update the logged-in user's own password."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return (
            jsonify({"error": "Invalid request", "message": "Request body must be valid JSON."}),
            400,
        )

    try:
        updated = auth_service.change_user_password(
            g.user["id"],
            payload.get("current_password", ""),
            payload.get("new_password", ""),
            payload.get("confirm_password", ""),
        )
        new_csrf = secrets.token_urlsafe(32)
        session["csrf_token"] = new_csrf
        g.user = updated
        return (
            jsonify(
                {
                    "message": "Password changed successfully.",
                    "csrf_token": new_csrf,
                }
            ),
            200,
        )
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except LookupError as exc:
        return jsonify({"error": "Not found", "message": str(exc)}), 404
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


# ---------------------------------------------------------------------------
# Admin User Management API Routes
# ---------------------------------------------------------------------------


@app.route("/api/admin/users", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN)
def get_admin_users():
    """List all registered accounts (Admin only; never exposes password hashes)."""
    try:
        users = auth_service.list_users()
        return jsonify({"count": len(users), "users": users}), 200
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/admin/users/<int:user_id>/status", methods=["POST"])
@roles_required(auth_service.ROLE_ADMIN)
def update_user_status(user_id: int):
    """Activate or deactivate a non-admin account (Admin only)."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("is_active"), bool):
        return (
            jsonify(
                {
                    "error": "Validation error",
                    "message": "Request JSON must include boolean field 'is_active'.",
                }
            ),
            400,
        )

    try:
        updated = auth_service.set_user_active_status(
            user_id=user_id,
            is_active=payload["is_active"],
            acting_user_id=g.user["id"],
        )
        action = "activated" if updated["is_active"] else "deactivated"
        return (
            jsonify(
                {
                    "message": f"Account for {updated['full_name']} {action}.",
                    "user": updated,
                }
            ),
            200,
        )
    except LookupError as exc:
        return jsonify({"error": "Not found", "message": str(exc)}), 404
    except auth_service.ForbiddenRoleError as exc:
        return jsonify({"error": "Forbidden", "message": str(exc)}), 403
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/driver/my-vehicle", methods=["GET"])
@roles_required(auth_service.ROLE_DRIVER)
def get_driver_my_vehicle():
    """Return live data strictly for the logged-in Driver's assigned vehicle."""
    assigned_id = g.user.get("assigned_vehicle_id")
    if not assigned_id:
        return (
            jsonify(
                {
                    "assigned": False,
                    "message": "Your vehicle has not been assigned yet. Please contact your administrator.",
                    "driver": {
                        "id": g.user["id"],
                        "full_name": g.user["full_name"],
                        "role_label": g.user["role_label"],
                    },
                }
            ),
            200,
        )

    try:
        vehicle_row = fetch_one(
            f"SELECT {_VEHICLE_COLUMNS} FROM vehicles WHERE vehicle_id = ?",
            (assigned_id,),
        )
        if vehicle_row is None:
            return (
                jsonify(
                    {
                        "assigned": False,
                        "message": "Your vehicle has not been assigned yet. Please contact your administrator.",
                    }
                ),
                200,
            )

        vehicle = _row_to_dict(vehicle_row)
        health = health_calculator.evaluate_vehicle_health(assigned_id)
        health["vehicle_model"] = vehicle["vehicle_model"]
        telemetry_history = health_calculator.get_telemetry_history(assigned_id, limit=20)
        alerts = alert_service.get_alerts(vehicle_id=assigned_id)
        latest_row = fetch_one(
            "SELECT MAX(id) AS latest_id, MAX(recorded_at) AS latest_at FROM telemetry WHERE vehicle_id = ?",
            (assigned_id,),
        )

        return (
            jsonify(
                {
                    "assigned": True,
                    "driver": {
                        "id": g.user["id"],
                        "full_name": g.user["full_name"],
                        "role_label": g.user["role_label"],
                    },
                    "vehicle": vehicle,
                    "health": health,
                    "telemetry_history": telemetry_history,
                    "alerts": alerts,
                    "latest_telemetry_id": latest_row["latest_id"] if latest_row else None,
                    "latest_telemetry_at": latest_row["latest_at"] if latest_row else None,
                }
            ),
            200,
        )
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/admin/users", methods=["POST"])
@roles_required(auth_service.ROLE_ADMIN)
def create_admin_managed_user():
    """Create a Fleet Manager or Driver account (Admin only; cannot create Admin)."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid request", "message": "Request body must be valid JSON."}), 400

    role = str(payload.get("role", auth_service.ROLE_DRIVER)).strip().lower()
    assigned_vehicle_id = payload.get("assigned_vehicle_id")
    try:
        user = auth_service.create_user(
            full_name=payload.get("full_name", ""),
            email=payload.get("email", ""),
            password=payload.get("password", ""),
            role=role,
            assigned_vehicle_id=assigned_vehicle_id,
            allow_admin=False,
            allow_elevated_roles=True,
        )
        return jsonify({"message": "Account created successfully.", "user": user}), 201
    except auth_service.DuplicateEmailError as exc:
        return jsonify({"error": "Duplicate email", "message": str(exc)}), 409
    except auth_service.VehicleAssignmentError as exc:
        return jsonify({"error": "Assignment conflict", "message": str(exc)}), 409
    except auth_service.ForbiddenRoleError as exc:
        return jsonify({"error": "Forbidden", "message": str(exc)}), 403
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/admin/users/<int:user_id>/assign-vehicle", methods=["POST"])
@roles_required(auth_service.ROLE_ADMIN)
def assign_driver_vehicle_endpoint(user_id: int):
    """Assign, reassign, or unassign a vehicle on a Driver account (Admin only)."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid request", "message": "Request body must be valid JSON."}), 400

    vehicle_id = payload.get("vehicle_id")
    try:
        updated = auth_service.assign_vehicle_to_driver(user_id=user_id, vehicle_id=vehicle_id)
        if updated["assigned_vehicle_id"]:
            msg = f"Assigned {updated['assigned_vehicle_id']} to {updated['full_name']}."
        else:
            msg = f"Unassigned vehicle from {updated['full_name']}."
        return jsonify({"message": msg, "user": updated}), 200
    except LookupError as exc:
        return jsonify({"error": "Not found", "message": str(exc)}), 404
    except auth_service.VehicleAssignmentError as exc:
        return jsonify({"error": "Assignment conflict", "message": str(exc)}), 409
    except auth_service.ForbiddenRoleError as exc:
        return jsonify({"error": "Forbidden", "message": str(exc)}), 403
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/admin/users/<int:user_id>", methods=["PUT"])
@roles_required(auth_service.ROLE_ADMIN)
def edit_admin_managed_user(user_id: int):
    """Edit a user's full name and email (Admin only)."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid request", "message": "Request body must be valid JSON."}), 400

    try:
        updated = auth_service.update_user_profile(
            user_id=user_id,
            full_name=payload.get("full_name", ""),
            email=payload.get("email", ""),
        )
        return jsonify({"message": "User updated successfully.", "user": updated}), 200
    except LookupError as exc:
        return jsonify({"error": "Not found", "message": str(exc)}), 404
    except auth_service.DuplicateEmailError as exc:
        return jsonify({"error": "Duplicate email", "message": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/admin/users/<int:user_id>/role", methods=["POST"])
@roles_required(auth_service.ROLE_ADMIN)
def update_user_role(user_id: int):
    """Assign Fleet Manager or User role to a non-admin account (Admin only)."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("role"), str):
        return (
            jsonify(
                {
                    "error": "Validation error",
                    "message": "Request JSON must include string field 'role'.",
                }
            ),
            400,
        )

    try:
        updated = auth_service.set_user_role(
            user_id=user_id,
            new_role=payload["role"],
            acting_user_id=g.user["id"],
        )
        return (
            jsonify(
                {
                    "message": f"Role for {updated['full_name']} updated to {updated['role_label']}.",
                    "user": updated,
                }
            ),
            200,
        )
    except LookupError as exc:
        return jsonify({"error": "Not found", "message": str(exc)}), 404
    except auth_service.ForbiddenRoleError as exc:
        return jsonify({"error": "Forbidden", "message": str(exc)}), 403
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


# ---------------------------------------------------------------------------
# Vehicle API Routes
# ---------------------------------------------------------------------------


def _parse_vehicle_payload(payload: dict, require_id_and_model: bool = True) -> tuple[dict, str | None]:
    """Validate and normalize vehicle fields for creation or update."""
    cleaned: dict = {}

    if require_id_and_model:
        raw_id = payload.get("vehicle_id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            return {}, "Required field(s) missing or empty: vehicle_id."
        cleaned["vehicle_id"] = raw_id.strip()

    if require_id_and_model or "vehicle_model" in payload:
        raw_model = payload.get("vehicle_model")
        if not isinstance(raw_model, str) or not raw_model.strip():
            return {}, "Required field(s) missing or empty: vehicle_model."
        cleaned["vehicle_model"] = raw_model.strip()

    for field in ("registration_number", "manufacturer", "vehicle_type", "fuel_type", "description"):
        if require_id_and_model or field in payload:
            raw_val = payload.get(field)
            if raw_val is not None and not isinstance(raw_val, str):
                return {}, f"Field '{field}' must be a string when provided."
            val = raw_val.strip() if isinstance(raw_val, str) else ""
            cleaned[field] = val or None

    if require_id_and_model or "status" in payload:
        raw_status = payload.get("status", "Active")
        if raw_status is None or raw_status == "":
            cleaned["status"] = "Active"
        elif isinstance(raw_status, str) and raw_status.strip().lower() in ("active", "inactive"):
            cleaned["status"] = "Active" if raw_status.strip().lower() == "active" else "Inactive"
        else:
            return {}, "Field 'status' must be 'Active' or 'Inactive'."

    if require_id_and_model or "manufacturing_year" in payload:
        raw_year = payload.get("manufacturing_year")
        if raw_year is None or raw_year == "":
            cleaned["manufacturing_year"] = None
        else:
            if isinstance(raw_year, bool):
                return {}, "Field 'manufacturing_year' must be a valid year."
            try:
                year_int = int(raw_year)
            except (TypeError, ValueError):
                return {}, "Field 'manufacturing_year' must be a valid year."
            if year_int < 1950 or year_int > 2035:
                return {}, "Field 'manufacturing_year' must be between 1950 and 2035."
            cleaned["manufacturing_year"] = year_int

    return cleaned, None


@app.route("/api/vehicles", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def get_vehicles():
    """Retrieve all registered vehicles with optional search, status, and type filters."""
    clauses: list[str] = []
    params: list[str] = []

    search = request.args.get("search", "").strip()
    if search:
        pattern = f"%{search}%"
        clauses.append(
            "(vehicle_id LIKE ? OR vehicle_model LIKE ? OR COALESCE(manufacturer, '') LIKE ? "
            "OR COALESCE(registration_number, '') LIKE ?)"
        )
        params.extend([pattern, pattern, pattern, pattern])

    status_filter = request.args.get("status", "").strip()
    if status_filter:
        clauses.append("LOWER(COALESCE(status, '')) = LOWER(?)")
        params.append(status_filter)

    type_filter = request.args.get("vehicle_type", "").strip()
    if type_filter:
        clauses.append("LOWER(COALESCE(vehicle_type, '')) = LOWER(?)")
        params.append(type_filter)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    try:
        rows = fetch_all(
            f"""
            SELECT {_VEHICLE_COLUMNS}
            FROM vehicles
            {where_sql}
            ORDER BY created_at DESC, id DESC
            """,
            params,
        )
        vehicles = [_row_to_dict(row) for row in rows]
        return jsonify({"count": len(vehicles), "vehicles": vehicles}), 200
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/vehicles", methods=["POST"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def create_vehicle():
    """Register a new vehicle with duplicate ID and registration number protection."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid request", "message": "Request body must be valid JSON."}), 400

    cleaned, validation_error = _parse_vehicle_payload(payload, require_id_and_model=True)
    if validation_error is not None:
        return jsonify({"error": "Validation error", "message": validation_error}), 400

    vehicle_id = cleaned["vehicle_id"]
    registration_number = cleaned["registration_number"]

    try:
        if fetch_one("SELECT id FROM vehicles WHERE vehicle_id = ?", (vehicle_id,)) is not None:
            return (
                jsonify(
                    {
                        "error": "Duplicate vehicle",
                        "message": f"Vehicle with vehicle_id '{vehicle_id}' already exists.",
                    }
                ),
                409,
            )

        if registration_number is not None:
            dup_reg = fetch_one(
                "SELECT id FROM vehicles WHERE UPPER(TRIM(registration_number)) = UPPER(TRIM(?))",
                (registration_number,),
            )
            if dup_reg is not None:
                return (
                    jsonify(
                        {
                            "error": "Duplicate registration number",
                            "message": f"Registration number '{registration_number}' is already registered.",
                        }
                    ),
                    409,
                )

        execute_query(
            """
            INSERT INTO vehicles (
                vehicle_id, vehicle_model, registration_number, status,
                manufacturer, vehicle_type, fuel_type, manufacturing_year, description
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cleaned["vehicle_id"],
                cleaned["vehicle_model"],
                cleaned["registration_number"],
                cleaned["status"],
                cleaned["manufacturer"],
                cleaned["vehicle_type"],
                cleaned["fuel_type"],
                cleaned["manufacturing_year"],
                cleaned["description"],
            ),
        )

        created_row = fetch_one(
            f"SELECT {_VEHICLE_COLUMNS} FROM vehicles WHERE vehicle_id = ?",
            (vehicle_id,),
        )
        vehicle_dict = _row_to_dict(created_row)

        if app_aws.is_aws_mode_enabled():
            try:
                app_aws.put_vehicle(vehicle_dict)
            except Exception:
                pass

        return (
            jsonify(
                {
                    "message": "Vehicle registered successfully.",
                    "vehicle": vehicle_dict,
                }
            ),
            201,
        )
    except sqlite3.Error as exc:
        if "UNIQUE constraint failed" in str(exc):
            return (
                jsonify(
                    {
                        "error": "Duplicate vehicle",
                        "message": "A vehicle with that Vehicle ID or registration number already exists.",
                    }
                ),
                409,
            )
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/vehicles/<string:vehicle_id>", methods=["GET"])
@login_required
def get_vehicle_by_id(vehicle_id: str):
    """Retrieve details of a single registered vehicle."""
    cleaned_id = vehicle_id.strip()
    if not cleaned_id:
        return jsonify({"error": "Validation error", "message": "Invalid vehicle_id."}), 400
    guard = _driver_vehicle_guard(cleaned_id)
    if guard is not None:
        return guard

    try:
        row = fetch_one(
            f"SELECT {_VEHICLE_COLUMNS} FROM vehicles WHERE vehicle_id = ?",
            (cleaned_id,),
        )
        if row is None:
            return (
                jsonify(
                    {
                        "error": "Not found",
                        "message": f"Vehicle '{cleaned_id}' was not found.",
                    }
                ),
                404,
            )
        return jsonify({"vehicle": _row_to_dict(row)}), 200
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/vehicles/<string:vehicle_id>", methods=["PUT"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def update_vehicle(vehicle_id: str):
    """Update vehicle metadata while preserving all historical telemetry, health, and alerts."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error
    cleaned_id = vehicle_id.strip()
    if not cleaned_id:
        return jsonify({"error": "Validation error", "message": "Invalid vehicle_id."}), 400

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid request", "message": "Request body must be valid JSON."}), 400

    cleaned, validation_error = _parse_vehicle_payload(payload, require_id_and_model=False)
    if validation_error is not None:
        return jsonify({"error": "Validation error", "message": validation_error}), 400
    if not cleaned:
        return jsonify({"error": "Validation error", "message": "No valid fields provided to update."}), 400

    try:
        existing = fetch_one(
            f"SELECT {_VEHICLE_COLUMNS} FROM vehicles WHERE vehicle_id = ?",
            (cleaned_id,),
        )
        if existing is None:
            return jsonify({"error": "Not found", "message": f"Vehicle '{cleaned_id}' was not found."}), 404

        new_reg = cleaned.get("registration_number")
        if "registration_number" in cleaned and new_reg is not None:
            dup_reg = fetch_one(
                """
                SELECT id FROM vehicles
                WHERE UPPER(TRIM(registration_number)) = UPPER(TRIM(?))
                  AND vehicle_id != ?
                """,
                (new_reg, cleaned_id),
            )
            if dup_reg is not None:
                return (
                    jsonify(
                        {
                            "error": "Duplicate registration number",
                            "message": f"Registration number '{new_reg}' is already registered.",
                        }
                    ),
                    409,
                )

        assignments = ", ".join(f"{col} = ?" for col in cleaned.keys())
        params = [*cleaned.values(), cleaned_id]
        execute_query(f"UPDATE vehicles SET {assignments} WHERE vehicle_id = ?", params)

        updated_row = fetch_one(
            f"SELECT {_VEHICLE_COLUMNS} FROM vehicles WHERE vehicle_id = ?",
            (cleaned_id,),
        )
        vehicle_dict = _row_to_dict(updated_row)

        if app_aws.is_aws_mode_enabled():
            try:
                app_aws.put_vehicle(vehicle_dict)
            except Exception:
                pass

        return jsonify({"message": "Vehicle updated successfully.", "vehicle": vehicle_dict}), 200
    except sqlite3.Error as exc:
        if "UNIQUE constraint failed" in str(exc):
            return (
                jsonify(
                    {
                        "error": "Duplicate registration number",
                        "message": "That registration number is already registered.",
                    }
                ),
                409,
            )
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/vehicles/<string:vehicle_id>/status", methods=["POST"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def update_vehicle_status(vehicle_id: str):
    """Activate or deactivate a vehicle without deleting its historical records."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error
    cleaned_id = vehicle_id.strip()
    payload = request.get_json(silent=True)
    raw_status = payload.get("status") if isinstance(payload, dict) else None
    if not isinstance(raw_status, str) or raw_status.strip().lower() not in ("active", "inactive"):
        return (
            jsonify(
                {
                    "error": "Validation error",
                    "message": "Request JSON must include status 'Active' or 'Inactive'.",
                }
            ),
            400,
        )
    next_status = "Active" if raw_status.strip().lower() == "active" else "Inactive"

    try:
        existing = fetch_one("SELECT id FROM vehicles WHERE vehicle_id = ?", (cleaned_id,))
        if existing is None:
            return jsonify({"error": "Not found", "message": f"Vehicle '{cleaned_id}' was not found."}), 404

        execute_query(
            "UPDATE vehicles SET status = ? WHERE vehicle_id = ?",
            (next_status, cleaned_id),
        )
        updated_row = fetch_one(
            f"SELECT {_VEHICLE_COLUMNS} FROM vehicles WHERE vehicle_id = ?",
            (cleaned_id,),
        )
        vehicle_dict = _row_to_dict(updated_row)

        if app_aws.is_aws_mode_enabled():
            try:
                app_aws.put_vehicle(vehicle_dict)
            except Exception:
                pass

        return (
            jsonify(
                {
                    "message": f"Vehicle {cleaned_id} status set to {next_status}.",
                    "vehicle": vehicle_dict,
                }
            ),
            200,
        )
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


# ---------------------------------------------------------------------------
# Health & Telemetry API Routes
# ---------------------------------------------------------------------------


@app.route("/api/health", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def get_all_vehicle_health():
    """Evaluate and return health information for all active registered vehicles."""
    try:
        results = health_calculator.evaluate_all_vehicles(save=False)
        latest_row = fetch_one(
            """
            SELECT MAX(id) AS latest_id, MAX(recorded_at) AS latest_at
            FROM telemetry
            """
        )
        return (
            jsonify(
                {
                    "count": len(results),
                    "latest_telemetry_id": latest_row["latest_id"] if latest_row else None,
                    "latest_telemetry_at": latest_row["latest_at"] if latest_row else None,
                    "vehicles": results,
                }
            ),
            200,
        )
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/vehicles/<string:vehicle_id>/health", methods=["GET"])
@login_required
def get_vehicle_health(vehicle_id: str):
    """Evaluate and return health information for a single registered vehicle."""
    cleaned_id = vehicle_id.strip()
    if not cleaned_id:
        return jsonify({"error": "Validation error", "message": "Invalid vehicle_id."}), 400
    guard = _driver_vehicle_guard(cleaned_id)
    if guard is not None:
        return guard

    try:
        vehicle = fetch_one(
            """
            SELECT vehicle_id, vehicle_model, status
            FROM vehicles
            WHERE vehicle_id = ?
            """,
            (cleaned_id,),
        )
        if vehicle is None:
            return (
                jsonify(
                    {
                        "error": "Not found",
                        "message": f"Vehicle '{cleaned_id}' was not found.",
                    }
                ),
                404,
            )

        result = health_calculator.evaluate_vehicle_health(cleaned_id)
        result["vehicle_model"] = vehicle["vehicle_model"]
        result["health_history"] = health_calculator.get_health_history(cleaned_id, limit=20)
        return jsonify({"health": result}), 200
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/vehicles/<string:vehicle_id>/telemetry", methods=["GET"])
@login_required
def get_vehicle_telemetry(vehicle_id: str):
    """Return recent telemetry history for a single registered vehicle."""
    cleaned_id = vehicle_id.strip()
    if not cleaned_id:
        return jsonify({"error": "Validation error", "message": "Invalid vehicle_id."}), 400
    guard = _driver_vehicle_guard(cleaned_id)
    if guard is not None:
        return guard

    raw_limit = request.args.get("limit", "20")
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        return (
            jsonify(
                {
                    "error": "Validation error",
                    "message": "Query parameter 'limit' must be a positive integer.",
                }
            ),
            400,
        )
    if limit < 1 or limit > 500:
        return (
            jsonify(
                {
                    "error": "Validation error",
                    "message": "Query parameter 'limit' must be between 1 and 500.",
                }
            ),
            400,
        )

    try:
        vehicle = fetch_one(
            "SELECT vehicle_id FROM vehicles WHERE vehicle_id = ?",
            (cleaned_id,),
        )
        if vehicle is None:
            return (
                jsonify(
                    {
                        "error": "Not found",
                        "message": f"Vehicle '{cleaned_id}' was not found.",
                    }
                ),
                404,
            )

        history = health_calculator.get_telemetry_history(cleaned_id, limit=limit)
        return (
            jsonify(
                {
                    "vehicle_id": cleaned_id,
                    "count": len(history),
                    "telemetry": history,
                }
            ),
            200,
        )
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


def _parse_utc_timestamp(value: object) -> datetime | None:
    """Parse a SQLite timestamp string into a timezone-aware UTC datetime."""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    normalized = text.replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(normalized, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _compute_telemetry_live_status(
    latest_recorded_at: str | None,
    freshness_seconds: int = 15,
) -> dict:
    """Determine live/stale/inactive status from actual SQLite telemetry timestamps."""
    parsed = _parse_utc_timestamp(latest_recorded_at)
    if parsed is None:
        return {
            "telemetry_live": False,
            "telemetry_status": "inactive",
            "latest_recorded_at": None,
            "age_seconds": None,
            "freshness_threshold_seconds": freshness_seconds,
        }
    age_seconds = max((datetime.now(timezone.utc) - parsed).total_seconds(), 0.0)
    is_live = age_seconds <= freshness_seconds
    return {
        "telemetry_live": is_live,
        "telemetry_status": "live" if is_live else "stale",
        "latest_recorded_at": latest_recorded_at,
        "age_seconds": round(age_seconds, 2),
        "freshness_threshold_seconds": freshness_seconds,
    }


@app.route("/api/telemetry/trends", methods=["GET"])
@login_required
def get_telemetry_trends():
    """Return chronological telemetry points for live dashboard line charts.

    Drivers are strictly restricted to their own assigned vehicle.
    """
    raw_limit = request.args.get("limit", "20")
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        return jsonify({"error": "Validation error", "message": "Query parameter 'limit' must be a positive integer."}), 400
    if limit < 1 or limit > 60:
        return jsonify({"error": "Validation error", "message": "Query parameter 'limit' must be between 1 and 60."}), 400

    vehicle_id = request.args.get("vehicle_id", "").strip()
    if g.user["role"] == auth_service.ROLE_DRIVER:
        assigned_id = g.user.get("assigned_vehicle_id")
        if not assigned_id:
            return jsonify({"error": "Forbidden", "message": "No vehicle is assigned to your account."}), 403
        if vehicle_id and vehicle_id != assigned_id:
            return jsonify({"error": "Forbidden", "message": "Drivers can only access their own assigned vehicle."}), 403
        vehicle_id = assigned_id
    try:
        if vehicle_id:
            if fetch_one("SELECT vehicle_id FROM vehicles WHERE vehicle_id = ?", (vehicle_id,)) is None:
                return jsonify({"error": "Not found", "message": f"Vehicle '{vehicle_id}' was not found."}), 404
            rows = fetch_all(
                """
                SELECT id,
                       vehicle_id,
                       recorded_at AS ts,
                       engine_temperature AS avg_temp,
                       battery_voltage AS avg_voltage,
                       engine_health AS avg_engine_health
                FROM telemetry
                WHERE vehicle_id = ?
                ORDER BY datetime(recorded_at) DESC, id DESC
                LIMIT ?
                """,
                (vehicle_id, limit),
            )
            mode = "vehicle"
        else:
            # Group into recent timestamp buckets across active vehicles so live
            # trends reflect real SQLite telemetry without unbounded scans.
            rows = fetch_all(
                """
                SELECT MAX(t.id) AS id,
                       t.recorded_at AS ts,
                       ROUND(AVG(t.engine_temperature), 2) AS avg_temp,
                       ROUND(AVG(t.battery_voltage), 2) AS avg_voltage,
                       ROUND(AVG(t.engine_health), 2) AS avg_engine_health,
                       COUNT(DISTINCT t.vehicle_id) AS vehicle_count
                FROM telemetry t
                INNER JOIN vehicles v ON t.vehicle_id = v.vehicle_id
                WHERE LOWER(COALESCE(v.status, '')) = 'active'
                GROUP BY t.recorded_at
                ORDER BY datetime(t.recorded_at) DESC, MAX(t.id) DESC
                LIMIT ?
                """,
                (limit,),
            )
            mode = "fleet"

        ordered = [_row_to_dict(r) for r in reversed(rows)]

        # Derive live/stale/inactive status purely from actual SQLite telemetry
        # timestamps (no dependency on simulator background-thread helpers).
        if vehicle_id:
            latest_ts_row = fetch_one(
                "SELECT MAX(recorded_at) AS latest_at FROM telemetry WHERE vehicle_id = ?",
                (vehicle_id,),
            )
        else:
            latest_ts_row = fetch_one(
                "SELECT MAX(recorded_at) AS latest_at FROM telemetry"
            )
        latest_recorded_at = latest_ts_row["latest_at"] if latest_ts_row else None
        live_status = _compute_telemetry_live_status(latest_recorded_at, freshness_seconds=15)

        # Build alert distribution from actual SQLite alert records.
        # Filter to the selected vehicle when specified; deduplicate Open alerts
        # per (vehicle_id, alert_type) so duplicate active alerts are never double-counted.
        if vehicle_id:
            alert_rows = fetch_all(
                """
                SELECT vehicle_id,
                       LOWER(COALESCE(alert_type, 'other')) AS alert_type,
                       LOWER(COALESCE(status, 'open')) AS status
                FROM alerts
                WHERE vehicle_id = ?
                """,
                (vehicle_id,),
            )
        else:
            alert_rows = fetch_all(
                """
                SELECT vehicle_id,
                       LOWER(COALESCE(alert_type, 'other')) AS alert_type,
                       LOWER(COALESCE(status, 'open')) AS status
                FROM alerts
                """
            )

        def _alert_category(raw_type: str) -> str:
            text = (raw_type or "").strip().lower()
            if "thermal" in text or "temp" in text:
                return "thermal"
            if "battery" in text or "volt" in text:
                return "battery"
            if "engine" in text or "usage" in text:
                return "engine"
            return text or "other"

        alert_distribution: dict[str, dict[str, int]] = {
            "thermal": {"open": 0, "resolved": 0, "total": 0},
            "battery": {"open": 0, "resolved": 0, "total": 0},
            "engine": {"open": 0, "resolved": 0, "total": 0},
        }
        seen_open_keys: set[tuple[str, str]] = set()
        for row in alert_rows:
            raw_type = row["alert_type"]
            category = _alert_category(raw_type)
            bucket = alert_distribution.setdefault(category, {"open": 0, "resolved": 0, "total": 0})
            if row["status"] == "resolved":
                bucket["resolved"] += 1
                bucket["total"] += 1
            else:
                dedup_key = (str(row["vehicle_id"]), raw_type)
                if dedup_key in seen_open_keys:
                    continue
                seen_open_keys.add(dedup_key)
                bucket["open"] += 1
                bucket["total"] += 1

        return (
            jsonify(
                {
                    "mode": mode,
                    "vehicle_id": vehicle_id or None,
                    "count": len(ordered),
                    "points": ordered,
                    "alert_distribution": alert_distribution,
                    "simulator_thread_running": live_status["telemetry_live"],
                    **live_status,
                }
            ),
            200,
        )
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/vehicles/<string:vehicle_id>/evaluate", methods=["POST"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def evaluate_vehicle(vehicle_id: str):
    """Evaluate a vehicle, optionally saving its health score and creating alerts."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error
    cleaned_id = vehicle_id.strip()
    if not cleaned_id:
        return jsonify({"error": "Validation error", "message": "Invalid vehicle_id."}), 400

    raw_body = request.get_data(cache=True)
    if raw_body and raw_body.strip():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return (
                jsonify(
                    {
                        "error": "Invalid request",
                        "message": "Request body must be valid JSON when provided.",
                    }
                ),
                400,
            )
    else:
        payload = {}

    save_score = payload.get("save_health_score", True)
    create_alerts = payload.get("generate_alerts", True)
    if not isinstance(save_score, bool) or not isinstance(create_alerts, bool):
        return (
            jsonify(
                {
                    "error": "Validation error",
                    "message": "Fields 'save_health_score' and 'generate_alerts' must be booleans.",
                }
            ),
            400,
        )

    try:
        vehicle = fetch_one(
            """
            SELECT vehicle_id, vehicle_model, status
            FROM vehicles
            WHERE vehicle_id = ?
            """,
            (cleaned_id,),
        )
        if vehicle is None:
            return (
                jsonify(
                    {
                        "error": "Not found",
                        "message": f"Vehicle '{cleaned_id}' was not found.",
                    }
                ),
                404,
            )

        result = health_calculator.evaluate_vehicle_health(cleaned_id)
        result["vehicle_model"] = vehicle["vehicle_model"]

        if result["health_score"] is None:
            return (
                jsonify(
                    {
                        "error": "Missing or invalid telemetry",
                        "message": result["error"] or "No valid telemetry available to evaluate.",
                        "health": result,
                        "health_score_id": None,
                        "alerts_created_count": 0,
                        "alerts_created": [],
                    }
                ),
                422,
            )

        health_score_id = None
        if save_score:
            health_score_id = health_calculator.save_health_score(result)

        created_alerts = []
        if create_alerts:
            created_alerts = alert_service.generate_alerts_for_result(result)

        aws_sync = None
        if app_aws.is_aws_mode_enabled():
            try:
                aws_sync = app_aws.sync_evaluation_to_aws(result, created_alerts)
            except Exception as exc:
                aws_sync = {"synced": False, "error": str(exc)}

        return (
            jsonify(
                {
                    "message": "Vehicle evaluated successfully.",
                    "health": result,
                    "health_score_id": health_score_id,
                    "alerts_created_count": len(created_alerts),
                    "alerts_created": created_alerts,
                    "aws_sync": aws_sync,
                }
            ),
            200,
        )
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


# ---------------------------------------------------------------------------
# Alerts API Routes
# ---------------------------------------------------------------------------


@app.route("/api/alerts", methods=["GET"])
@login_required
def get_alerts():
    """Retrieve stored maintenance alerts, with optional vehicle_id and status filters."""
    vehicle_id = None
    if "vehicle_id" in request.args:
        raw_vehicle_id = request.args.get("vehicle_id", "").strip()
        if not raw_vehicle_id:
            return (
                jsonify(
                    {
                        "error": "Validation error",
                        "message": "Query parameter 'vehicle_id' cannot be empty.",
                    }
                ),
                400,
            )
        vehicle_id = raw_vehicle_id

    if g.user["role"] == auth_service.ROLE_DRIVER:
        assigned_id = g.user.get("assigned_vehicle_id")
        if not assigned_id:
            return jsonify({"count": 0, "alerts": []}), 200
        if vehicle_id is not None and vehicle_id != assigned_id:
            return jsonify({"error": "Forbidden", "message": "Drivers can only view alerts for their assigned vehicle."}), 403
        vehicle_id = assigned_id

    raw_status = request.args.get("status")
    status = raw_status.strip() if isinstance(raw_status, str) and raw_status.strip() else None
    raw_severity = request.args.get("severity")
    severity = raw_severity.strip() if isinstance(raw_severity, str) and raw_severity.strip() else None
    raw_search = request.args.get("search")
    search = raw_search.strip() if isinstance(raw_search, str) and raw_search.strip() else None

    try:
        alerts = alert_service.get_alerts(
            vehicle_id=vehicle_id,
            status=status,
            severity=severity,
            search=search,
        )
        return jsonify({"count": len(alerts), "alerts": alerts}), 200
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/alerts/<int:alert_id>/resolve", methods=["POST"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def resolve_alert_endpoint(alert_id: int):
    """Resolve an Open alert using alert_service.resolve_alert()."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error
    if alert_id < 1:
        return (
            jsonify(
                {
                    "error": "Validation error",
                    "message": "alert_id must be a positive integer.",
                }
            ),
            400,
        )

    try:
        existing = fetch_one(
            """
            SELECT id, vehicle_id, alert_type, message, severity, status, created_at
            FROM alerts
            WHERE id = ?
            """,
            (alert_id,),
        )
        if existing is None:
            return (
                jsonify(
                    {
                        "error": "Not found",
                        "message": f"Alert #{alert_id} was not found.",
                    }
                ),
                404,
            )

        if str(existing["status"] or "").strip().lower() == alert_service.STATUS_RESOLVED.lower():
            return (
                jsonify(
                    {
                        "error": "Conflict",
                        "message": f"Alert #{alert_id} is already resolved.",
                    }
                ),
                409,
            )

        resolved = alert_service.resolve_alert(alert_id)
        if not resolved:
            return (
                jsonify(
                    {
                        "error": "Conflict",
                        "message": f"Alert #{alert_id} could not be resolved.",
                    }
                ),
                409,
            )

        updated = fetch_one(
            """
            SELECT id, vehicle_id, alert_type, message, severity, status, created_at
            FROM alerts
            WHERE id = ?
            """,
            (alert_id,),
        )
        return (
            jsonify(
                {
                    "message": f"Alert #{alert_id} resolved successfully.",
                    "alert": _row_to_dict(updated),
                }
            ),
            200,
        )
    except ValueError as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


# ---------------------------------------------------------------------------
# Dashboard API Routes
# ---------------------------------------------------------------------------


@app.route("/api/dashboard", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def get_dashboard_stats():
    """Return summary fleet statistics derived from stored vehicles, health scores, and alerts."""
    try:
        total_row = fetch_one("SELECT COUNT(*) AS total FROM vehicles")
        total_vehicles = total_row["total"] if total_row is not None else 0

        active_row = fetch_one(
            "SELECT COUNT(*) AS total FROM vehicles WHERE LOWER(COALESCE(status, '')) = 'active'"
        )
        active_vehicles = active_row["total"] if active_row is not None else 0
        inactive_vehicles = max(total_vehicles - active_vehicles, 0)

        risk_rows = fetch_all(
            """
            SELECT LOWER(COALESCE(hs.risk_level, '')) AS risk_level, COUNT(*) AS count
            FROM vehicles v
            INNER JOIN (
                SELECT h1.vehicle_id, h1.risk_level
                FROM health_scores h1
                INNER JOIN (
                    SELECT vehicle_id, MAX(id) AS max_id
                    FROM health_scores
                    GROUP BY vehicle_id
                ) latest ON h1.id = latest.max_id
            ) hs ON v.vehicle_id = hs.vehicle_id
            GROUP BY LOWER(COALESCE(hs.risk_level, ''))
            """
        )

        healthy_vehicles = 0
        maintenance_required = 0
        critical_vehicles = 0

        for row in risk_rows:
            risk = row["risk_level"].strip()
            count = row["count"]
            if risk in ("healthy", "low"):
                healthy_vehicles += count
            elif risk in ("maintenance required", "warning", "medium", "moderate", "high"):
                maintenance_required += count
            elif risk == "critical":
                critical_vehicles += count

        open_alerts_row = fetch_one(
            "SELECT COUNT(*) AS total FROM alerts WHERE LOWER(COALESCE(status, '')) = 'open'"
        )
        open_alerts = open_alerts_row["total"] if open_alerts_row is not None else 0

        live_results = health_calculator.evaluate_all_vehicles(save=False)
        scores = [
            r["health_score"]
            for r in live_results
            if isinstance(r.get("health_score"), (int, float))
        ]
        avg_health_score = round(sum(scores) / len(scores), 2) if scores else None

        latest_row = fetch_one(
            """
            SELECT MAX(id) AS latest_id, MAX(recorded_at) AS latest_at
            FROM telemetry
            """
        )

        recent_alerts = alert_service.get_alerts()[:5]

        return (
            jsonify(
                {
                    "total_vehicles": total_vehicles,
                    "active_vehicles": active_vehicles,
                    "inactive_vehicles": inactive_vehicles,
                    "healthy_vehicles": healthy_vehicles,
                    "vehicles_requiring_maintenance": maintenance_required,
                    "critical_vehicles": critical_vehicles,
                    "open_alerts": open_alerts,
                    "average_health_score": avg_health_score,
                    "latest_telemetry_id": latest_row["latest_id"] if latest_row else None,
                    "latest_telemetry_at": latest_row["latest_at"] if latest_row else None,
                    "aws_mode": app_aws.get_aws_config()["mode"],
                    "recent_alerts": recent_alerts,
                }
            ),
            200,
        )
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


# ---------------------------------------------------------------------------
# Reports & CSV Export API Routes
# ---------------------------------------------------------------------------


def _build_reports_data() -> dict:
    """Assemble live fleet health, telemetry, fault, and alert summaries from SQLite."""
    vehicles = [_row_to_dict(r) for r in fetch_all(f"SELECT {_VEHICLE_COLUMNS} FROM vehicles ORDER BY vehicle_id")]
    evaluations = health_calculator.evaluate_all_vehicles(save=False)
    eval_by_id = {item["vehicle_id"]: item for item in evaluations}

    alerts = alert_service.get_alerts()
    fault_distribution: dict[str, int] = {}
    for ev in evaluations:
        for fault in ev.get("faults", []):
            ftype = fault.get("fault_type", "unknown")
            fault_distribution[ftype] = fault_distribution.get(ftype, 0) + 1

    telemetry_stats_row = fetch_one(
        """
        SELECT COUNT(*) AS total_readings,
               AVG(engine_temperature) AS avg_temp,
               MIN(engine_temperature) AS min_temp,
               MAX(engine_temperature) AS max_temp,
               AVG(engine_health) AS avg_engine_health,
               AVG(battery_voltage) AS avg_voltage,
               MIN(battery_voltage) AS min_voltage,
               MAX(battery_voltage) AS max_voltage,
               MAX(usage_hours) AS max_usage_hours
        FROM telemetry
        """
    )

    vehicle_rows = []
    critical_list = []
    warning_list = []
    healthy_count = 0
    for vehicle in vehicles:
        vid = vehicle["vehicle_id"]
        ev = eval_by_id.get(vid)
        merged = {
            **vehicle,
            "health_score": ev["health_score"] if ev else None,
            "health_status": ev["status"] if ev else "Inactive" if vehicle["status"] != "Active" else "Unknown",
            "fault_count": len(ev.get("faults", [])) if ev else 0,
            "recommendation": ev["recommendation"] if ev else "Vehicle is inactive or has no telemetry.",
            "telemetry": ev.get("telemetry") if ev else None,
        }
        vehicle_rows.append(merged)
        if merged["health_status"] == "Critical":
            critical_list.append(merged)
        elif merged["health_status"] == "Warning":
            warning_list.append(merged)
        elif merged["health_status"] == "Healthy":
            healthy_count += 1

    def _r(val, digits=2):
        return round(float(val), digits) if val is not None else None

    return {
        "total_vehicles": len(vehicles),
        "active_vehicles": sum(1 for v in vehicles if str(v.get("status", "")).lower() == "active"),
        "healthy_vehicles": healthy_count,
        "warning_vehicles": len(warning_list),
        "critical_vehicles": len(critical_list),
        "critical_list": critical_list,
        "warning_list": warning_list,
        "vehicles": vehicle_rows,
        "fault_distribution": fault_distribution,
        "telemetry_summary": {
            "total_readings": telemetry_stats_row["total_readings"] if telemetry_stats_row else 0,
            "avg_temperature": _r(telemetry_stats_row["avg_temp"], 1) if telemetry_stats_row else None,
            "min_temperature": _r(telemetry_stats_row["min_temp"], 1) if telemetry_stats_row else None,
            "max_temperature": _r(telemetry_stats_row["max_temp"], 1) if telemetry_stats_row else None,
            "avg_engine_health": _r(telemetry_stats_row["avg_engine_health"], 2) if telemetry_stats_row else None,
            "avg_voltage": _r(telemetry_stats_row["avg_voltage"], 2) if telemetry_stats_row else None,
            "min_voltage": _r(telemetry_stats_row["min_voltage"], 2) if telemetry_stats_row else None,
            "max_voltage": _r(telemetry_stats_row["max_voltage"], 2) if telemetry_stats_row else None,
            "max_usage_hours": _r(telemetry_stats_row["max_usage_hours"], 2) if telemetry_stats_row else None,
        },
        "alert_summary": {
            "total": len(alerts),
            "open": sum(1 for a in alerts if str(a.get("status", "")).lower() == "open"),
            "resolved": sum(1 for a in alerts if str(a.get("status", "")).lower() == "resolved"),
            "critical": sum(1 for a in alerts if str(a.get("severity", "")).lower() == "critical"),
            "warning": sum(1 for a in alerts if str(a.get("severity", "")).lower() == "warning"),
        },
    }


@app.route("/api/reports", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def get_reports():
    """Return structured fleet reports and analytics."""
    try:
        return jsonify(_build_reports_data()), 200
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/reports/export/vehicles", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def export_vehicles_csv():
    """Export fleet vehicle inventory and latest health status as CSV."""
    try:
        report = _build_reports_data()
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "Vehicle ID",
                "Vehicle Model",
                "Manufacturer",
                "Registration Number",
                "Vehicle Type",
                "Fuel Type",
                "Manufacturing Year",
                "Status",
                "Health Score",
                "Health Status",
                "Fault Count",
                "Engine Temperature (C)",
                "Engine Health (%)",
                "Battery Voltage (V)",
                "Usage Hours (h)",
                "Recommendation",
            ]
        )
        for v in report["vehicles"]:
            t = v.get("telemetry") or {}
            writer.writerow(
                [
                    v.get("vehicle_id", ""),
                    v.get("vehicle_model", ""),
                    v.get("manufacturer") or "",
                    v.get("registration_number") or "",
                    v.get("vehicle_type") or "",
                    v.get("fuel_type") or "",
                    v.get("manufacturing_year") or "",
                    v.get("status") or "",
                    v.get("health_score") if v.get("health_score") is not None else "",
                    v.get("health_status") or "",
                    v.get("fault_count", 0),
                    t.get("engine_temperature", ""),
                    t.get("engine_health", ""),
                    t.get("battery_voltage", ""),
                    t.get("usage_hours", ""),
                    v.get("recommendation") or "",
                ]
            )
        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=fleet_vehicles_report.csv"},
        )
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/reports/export/alerts", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def export_alerts_csv():
    """Export all stored maintenance alerts as CSV."""
    try:
        alerts = alert_service.get_alerts()
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            ["Alert ID", "Vehicle ID", "Vehicle Model", "Fault Type", "Severity", "Status", "Message", "Created At"]
        )
        for alert in alerts:
            writer.writerow(
                [
                    alert.get("id", ""),
                    alert.get("vehicle_id", ""),
                    alert.get("vehicle_model") or "",
                    alert.get("alert_type", ""),
                    alert.get("severity", ""),
                    alert.get("status", ""),
                    alert.get("message", ""),
                    alert.get("created_at", ""),
                ]
            )
        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=fleet_alerts_report.csv"},
        )
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


# ---------------------------------------------------------------------------
# Simulation Management & AWS Status API Routes
# ---------------------------------------------------------------------------


@app.route("/api/simulation/status", methods=["GET"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def simulation_status():
    """Return live simulator status and latest readings."""
    return jsonify(simulator.get_simulation_status()), 200


@app.route("/api/simulation/start", methods=["POST"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def simulation_start():
    """Start the single-instance background simulator (Admin and Fleet Manager)."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error

    raw_body = request.get_data(cache=True)
    payload = request.get_json(silent=True) if raw_body and raw_body.strip() else {}
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid request", "message": "Request body must be valid JSON."}), 400

    interval = payload.get("interval_seconds", simulator.DEFAULT_INTERVAL_SECONDS)
    try:
        status = simulator.start_background_simulation(interval_seconds=float(interval))
        return jsonify(status), 200
    except (TypeError, ValueError) as exc:
        return jsonify({"error": "Validation error", "message": str(exc)}), 400


@app.route("/api/simulation/stop", methods=["POST"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def simulation_stop():
    """Stop the background simulator (Admin and Fleet Manager)."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error
    status = simulator.stop_background_simulation()
    return jsonify(status), 200


@app.route("/api/simulation/run-once", methods=["POST"])
@roles_required(auth_service.ROLE_ADMIN, auth_service.ROLE_FLEET_MANAGER)
def simulation_run_once():
    """Run one simulation cycle immediately and update health scores & alerts."""
    csrf_error = csrf_protect_api()
    if csrf_error is not None:
        return csrf_error
    try:
        outcome = simulator.run_single_cycle_with_updates(evaluate_and_alert=True)
        return jsonify({"message": "Simulation cycle completed.", **outcome}), 200
    except (sqlite3.Error, ValueError) as exc:
        return jsonify({"error": "Simulation error", "message": str(exc)}), 500


@app.route("/api/aws/status", methods=["GET"])
@login_required
def aws_status():
    """Return non-secret AWS configuration and mode status."""
    return jsonify(app_aws.get_aws_config()), 200


if __name__ == "__main__":
    debug_enabled = os.environ.get("FLASK_DEBUG", "").lower() in ("1", "true", "yes")
    app.run(host="127.0.0.1", port=5000, debug=debug_enabled)
