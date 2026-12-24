"""Alert generation and lifecycle management for Connected Fleet Telemetry.

Consumes fault results produced by ``health_calculator.py`` and persists open
alerts into the existing SQLite ``alerts`` table using ``database.py`` helpers.
"""

from __future__ import annotations

import argparse
import sqlite3

import health_calculator
from database import execute_query, fetch_all, fetch_one

SUPPORTED_FAULT_TYPES = ("thermal_fault", "battery_fault", "engine_condition")

STATUS_OPEN = "Open"
STATUS_RESOLVED = "Resolved"

SEVERITY_INFO = "Info"
SEVERITY_WARNING = "Warning"
SEVERITY_CRITICAL = "Critical"


def get_open_alert(vehicle_id: str, alert_type: str) -> dict | None:
    """Return the active (Open) alert for a vehicle and fault type, if any."""
    cleaned_id = _clean_vehicle_id(vehicle_id)
    cleaned_type = _clean_alert_type(alert_type)

    row = fetch_one(
        """
        SELECT a.id, a.vehicle_id, v.vehicle_model, a.alert_type, a.message,
               a.severity, a.status, a.created_at
        FROM alerts a
        LEFT JOIN vehicles v ON a.vehicle_id = v.vehicle_id
        WHERE a.vehicle_id = ?
          AND LOWER(COALESCE(a.alert_type, '')) = LOWER(?)
          AND LOWER(COALESCE(a.status, '')) = LOWER(?)
        ORDER BY a.id DESC
        LIMIT 1
        """,
        (cleaned_id, cleaned_type, STATUS_OPEN),
    )
    if row is None:
        return None
    return dict(row)


def get_alerts(
    vehicle_id: str | None = None,
    status: str | None = None,
    severity: str | None = None,
    search: str | None = None,
) -> list[dict]:
    """Retrieve stored alerts ordered newest first, with optional filters."""
    clauses: list[str] = []
    params: list[str] = []

    if vehicle_id is not None:
        clauses.append("a.vehicle_id = ?")
        params.append(_clean_vehicle_id(vehicle_id))
    if status is not None and status.strip():
        clauses.append("LOWER(COALESCE(a.status, '')) = LOWER(?)")
        params.append(status.strip())
    if severity is not None and severity.strip():
        clauses.append("LOWER(COALESCE(a.severity, '')) = LOWER(?)")
        params.append(severity.strip())
    if search is not None and search.strip():
        pattern = f"%{search.strip()}%"
        clauses.append(
            "(a.vehicle_id LIKE ? OR COALESCE(v.vehicle_model, '') LIKE ? "
            "OR COALESCE(a.alert_type, '') LIKE ? OR COALESCE(a.message, '') LIKE ?)"
        )
        params.extend([pattern, pattern, pattern, pattern])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = fetch_all(
        f"""
        SELECT a.id, a.vehicle_id, v.vehicle_model, a.alert_type, a.message,
               a.severity, a.status, a.created_at
        FROM alerts a
        LEFT JOIN vehicles v ON a.vehicle_id = v.vehicle_id
        {where_sql}
        ORDER BY a.created_at DESC, a.id DESC
        """,
        params,
    )
    return [dict(row) for row in rows]


def create_alert(
    vehicle_id: str,
    alert_type: str,
    severity: str,
    message: str,
) -> dict | None:
    """Insert a new Open alert unless an Open alert already exists for this fault.

    Returns the newly created alert dictionary (including ``created_at``), or
    ``None`` if an active duplicate alert already exists.
    """
    cleaned_id = _clean_vehicle_id(vehicle_id)
    cleaned_type = _clean_alert_type(alert_type)
    normalized_severity = _normalize_severity(severity)
    cleaned_message = str(message or "").strip()
    if not cleaned_message:
        cleaned_message = f"Detected {cleaned_type.replace('_', ' ')} on vehicle {cleaned_id}."

    if get_open_alert(cleaned_id, cleaned_type) is not None:
        return None

    alert_id = execute_query(
        """
        INSERT INTO alerts (
            vehicle_id,
            alert_type,
            message,
            severity,
            status
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (cleaned_id, cleaned_type, cleaned_message, normalized_severity, STATUS_OPEN),
    )

    row = fetch_one(
        """
        SELECT a.id, a.vehicle_id, v.vehicle_model, a.alert_type, a.message,
               a.severity, a.status, a.created_at
        FROM alerts a
        LEFT JOIN vehicles v ON a.vehicle_id = v.vehicle_id
        WHERE a.id = ?
        """,
        (alert_id,),
    )
    if row is None:
        return None
    return dict(row)


def resolve_alert(alert_id: int) -> bool:
    """Mark an Open alert as Resolved so future occurrences can raise a new alert."""
    if not isinstance(alert_id, int) or isinstance(alert_id, bool) or alert_id < 1:
        raise ValueError("alert_id must be a positive integer.")

    existing = fetch_one(
        """
        SELECT id, status
        FROM alerts
        WHERE id = ?
        """,
        (alert_id,),
    )
    if existing is None:
        return False
    if str(existing["status"] or "").strip().lower() == STATUS_RESOLVED.lower():
        return False

    execute_query(
        """
        UPDATE alerts
        SET status = ?
        WHERE id = ?
        """,
        (STATUS_RESOLVED, alert_id),
    )
    return True


def resolve_vehicle_alerts(
    vehicle_id: str,
    alert_type: str | None = None,
) -> int:
    """Resolve all Open alerts for a vehicle (optionally for one fault type)."""
    cleaned_id = _clean_vehicle_id(vehicle_id)
    if alert_type is not None:
        cleaned_type = _clean_alert_type(alert_type)
        open_rows = fetch_all(
            """
            SELECT id
            FROM alerts
            WHERE vehicle_id = ?
              AND LOWER(COALESCE(alert_type, '')) = LOWER(?)
              AND LOWER(COALESCE(status, '')) = LOWER(?)
            """,
            (cleaned_id, cleaned_type, STATUS_OPEN),
        )
    else:
        open_rows = fetch_all(
            """
            SELECT id
            FROM alerts
            WHERE vehicle_id = ?
              AND LOWER(COALESCE(status, '')) = LOWER(?)
            """,
            (cleaned_id, STATUS_OPEN),
        )

    resolved_count = 0
    for row in open_rows:
        if resolve_alert(int(row["id"])):
            resolved_count += 1
    return resolved_count


def generate_alerts_for_result(result: dict | None) -> list[dict]:
    """Create alerts for supported faults in a health_calculator evaluation dict.

    Safely returns an empty list when telemetry is missing/invalid or when a
    database error occurs.
    """
    if not isinstance(result, dict):
        return []

    raw_vehicle_id = result.get("vehicle_id")
    if not isinstance(raw_vehicle_id, str) or not raw_vehicle_id.strip():
        return []
    vehicle_id = raw_vehicle_id.strip()

    if str(result.get("status", "")).strip().lower() == "unknown":
        return []

    faults = result.get("faults")
    if not isinstance(faults, list) or not faults:
        return []

    created: list[dict] = []
    for fault in faults:
        if not isinstance(fault, dict):
            continue
        fault_type = str(fault.get("fault_type", "")).strip().lower()
        if fault_type not in SUPPORTED_FAULT_TYPES:
            continue

        severity = _normalize_severity(fault.get("severity"))
        message = _build_fault_message(vehicle_id, fault_type, fault)

        try:
            alert = create_alert(vehicle_id, fault_type, severity, message)
            if alert is not None:
                created.append(alert)
        except sqlite3.Error as exc:
            print(f"Database error while creating '{fault_type}' alert for {vehicle_id}: {exc}")
        except ValueError as exc:
            print(f"Skipped invalid '{fault_type}' alert for {vehicle_id}: {exc}")

    return created


def process_vehicle_alerts(vehicle_id: str) -> list[dict]:
    """Evaluate a single vehicle via health_calculator and generate fault alerts."""
    try:
        cleaned_id = _clean_vehicle_id(vehicle_id)
        result = health_calculator.evaluate_vehicle_health(cleaned_id)
        return generate_alerts_for_result(result)
    except (sqlite3.Error, ValueError) as exc:
        print(f"Could not process alerts for {vehicle_id}: {exc}")
        return []


def process_all_vehicle_alerts() -> list[dict]:
    """Evaluate all active vehicles via health_calculator and create fault alerts."""
    try:
        results = health_calculator.evaluate_all_vehicles(save=False)
    except sqlite3.Error as exc:
        print(f"Database error while evaluating vehicles for alerts: {exc}")
        return []

    created: list[dict] = []
    for result in results:
        created.extend(generate_alerts_for_result(result))
    return created


# ---------------------------------------------------------------------------
# Internal Validation & Formatting Helpers
# ---------------------------------------------------------------------------


def _clean_vehicle_id(vehicle_id: str) -> str:
    if not isinstance(vehicle_id, str) or not vehicle_id.strip():
        raise ValueError("vehicle_id is required.")
    return vehicle_id.strip()


def _clean_alert_type(alert_type: str) -> str:
    if not isinstance(alert_type, str) or not alert_type.strip():
        raise ValueError("alert_type is required.")
    normalized = alert_type.strip().lower()
    if normalized not in SUPPORTED_FAULT_TYPES:
        supported = ", ".join(SUPPORTED_FAULT_TYPES)
        raise ValueError(f"Unsupported alert_type '{alert_type}'. Expected one of: {supported}.")
    return normalized


def _normalize_severity(raw_severity: object) -> str:
    text = str(raw_severity or "").strip().lower()
    if text == "critical":
        return SEVERITY_CRITICAL
    if text in ("info", "informational"):
        return SEVERITY_INFO
    return SEVERITY_WARNING


def _build_fault_message(vehicle_id: str, fault_type: str, fault: dict) -> str:
    raw_message = fault.get("message")
    if isinstance(raw_message, str) and raw_message.strip():
        return raw_message.strip()
    metric = fault.get("metric")
    value = fault.get("value")
    if metric is not None and value is not None:
        return f"Detected {fault_type.replace('_', ' ')} on {vehicle_id}: {metric}={value}."
    return f"Detected {fault_type.replace('_', ' ')} on {vehicle_id}."


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate and inspect vehicle fault alerts.")
    parser.add_argument(
        "--list",
        action="store_true",
        help="List stored alerts without generating new ones.",
    )
    args = parser.parse_args()

    try:
        if args.list:
            alerts = get_alerts()
            if not alerts:
                print("No alerts stored.")
                return
            for alert in alerts:
                print(
                    f"  #{alert['id']} {alert['vehicle_id']:<12} {alert['alert_type']:<17} "
                    f"{alert['severity']:<8} {alert['status']:<8} {alert['created_at']}  "
                    f"{alert['message']}"
                )
            return

        created = process_all_vehicle_alerts()
        print(f"Created {len(created)} new alert(s).")
        for alert in created:
            print(
                f"  #{alert['id']} {alert['vehicle_id']:<12} {alert['alert_type']:<17} "
                f"{alert['severity']:<8} {alert['status']:<8} {alert['message']}"
            )
    except sqlite3.Error as exc:
        print(f"Database error: {exc}")


if __name__ == "__main__":
    main()
