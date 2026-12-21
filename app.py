"""Flask backend for Connected Fleet Telemetry & Condition-Based Maintenance Platform."""

import sqlite3
from flask import Flask, jsonify, render_template, request
from flask_cors import CORS

from database import execute_query, fetch_all, fetch_one, init_db

app = Flask(__name__)
CORS(app)

# Initialize SQLite database tables on startup
init_db()


def _row_to_dict(row: sqlite3.Row) -> dict:
    """Convert a sqlite3.Row object into a plain dictionary."""
    return dict(row)


# ---------------------------------------------------------------------------
# Error Handlers
# ---------------------------------------------------------------------------


@app.errorhandler(400)
def handle_bad_request(error):
    return jsonify({"error": "Bad request", "message": str(error.description)}), 400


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
# Page Routes
# ---------------------------------------------------------------------------


@app.route("/", methods=["GET"])
def index():
    """Render the main dashboard page."""
    return render_template("index.html")


@app.route("/vehicles", methods=["GET"])
def vehicles_page():
    """Render the vehicle registration and roster page."""
    return render_template("vehicles.html")


# ---------------------------------------------------------------------------
# Vehicle API Routes
# ---------------------------------------------------------------------------


@app.route("/api/vehicles", methods=["GET"])
def get_vehicles():
    """Retrieve all registered vehicles."""
    try:
        rows = fetch_all(
            """
            SELECT id, vehicle_id, vehicle_model, registration_number, status, created_at
            FROM vehicles
            ORDER BY created_at DESC, id DESC
            """
        )
        vehicles = [_row_to_dict(row) for row in rows]
        return jsonify({"count": len(vehicles), "vehicles": vehicles}), 200
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/vehicles", methods=["POST"])
def create_vehicle():
    """Register a new vehicle."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid request", "message": "Request body must be valid JSON."}), 400

    raw_vehicle_id = payload.get("vehicle_id")
    raw_vehicle_model = payload.get("vehicle_model")
    raw_registration_number = payload.get("registration_number")

    missing_fields = []
    if not isinstance(raw_vehicle_id, str) or not raw_vehicle_id.strip():
        missing_fields.append("vehicle_id")
    if not isinstance(raw_vehicle_model, str) or not raw_vehicle_model.strip():
        missing_fields.append("vehicle_model")

    if missing_fields:
        return (
            jsonify(
                {
                    "error": "Validation error",
                    "message": f"Required field(s) missing or empty: {', '.join(missing_fields)}.",
                }
            ),
            400,
        )

    if raw_registration_number is not None and not isinstance(raw_registration_number, str):
        return (
            jsonify(
                {
                    "error": "Validation error",
                    "message": "Field 'registration_number' must be a string when provided.",
                }
            ),
            400,
        )

    vehicle_id = raw_vehicle_id.strip()
    vehicle_model = raw_vehicle_model.strip()
    registration_number = (
        raw_registration_number.strip() if isinstance(raw_registration_number, str) and raw_registration_number.strip() else None
    )

    try:
        existing = fetch_one(
            "SELECT id FROM vehicles WHERE vehicle_id = ?",
            (vehicle_id,),
        )
        if existing is not None:
            return (
                jsonify(
                    {
                        "error": "Duplicate vehicle",
                        "message": f"Vehicle with vehicle_id '{vehicle_id}' already exists.",
                    }
                ),
                409,
            )

        execute_query(
            """
            INSERT INTO vehicles (vehicle_id, vehicle_model, registration_number)
            VALUES (?, ?, ?)
            """,
            (vehicle_id, vehicle_model, registration_number),
        )

        created_row = fetch_one(
            """
            SELECT id, vehicle_id, vehicle_model, registration_number, status, created_at
            FROM vehicles
            WHERE vehicle_id = ?
            """,
            (vehicle_id,),
        )
        return (
            jsonify(
                {
                    "message": "Vehicle registered successfully.",
                    "vehicle": _row_to_dict(created_row),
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
                        "message": f"Vehicle with vehicle_id '{vehicle_id}' already exists.",
                    }
                ),
                409,
            )
        return jsonify({"error": "Database error", "message": str(exc)}), 500


@app.route("/api/vehicles/<string:vehicle_id>", methods=["GET"])
def get_vehicle_by_id(vehicle_id: str):
    """Retrieve details of a single registered vehicle."""
    cleaned_id = vehicle_id.strip()
    if not cleaned_id:
        return jsonify({"error": "Validation error", "message": "Invalid vehicle_id."}), 400

    try:
        row = fetch_one(
            """
            SELECT id, vehicle_id, vehicle_model, registration_number, status, created_at
            FROM vehicles
            WHERE vehicle_id = ?
            """,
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


# ---------------------------------------------------------------------------
# Alerts API Routes
# ---------------------------------------------------------------------------


@app.route("/api/alerts", methods=["GET"])
def get_alerts():
    """Retrieve all maintenance alerts."""
    try:
        rows = fetch_all(
            """
            SELECT id, vehicle_id, alert_type, message, severity, status, created_at
            FROM alerts
            ORDER BY created_at DESC, id DESC
            """
        )
        alerts = [_row_to_dict(row) for row in rows]
        return jsonify({"count": len(alerts), "alerts": alerts}), 200
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


# ---------------------------------------------------------------------------
# Dashboard API Routes
# ---------------------------------------------------------------------------


@app.route("/api/dashboard", methods=["GET"])
def get_dashboard_stats():
    """Return summary fleet statistics derived from stored vehicles and health scores."""
    try:
        total_row = fetch_one("SELECT COUNT(*) AS total FROM vehicles")
        total_vehicles = total_row["total"] if total_row is not None else 0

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

        return (
            jsonify(
                {
                    "total_vehicles": total_vehicles,
                    "healthy_vehicles": healthy_vehicles,
                    "vehicles_requiring_maintenance": maintenance_required,
                    "critical_vehicles": critical_vehicles,
                }
            ),
            200,
        )
    except sqlite3.Error as exc:
        return jsonify({"error": "Database error", "message": str(exc)}), 500


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
