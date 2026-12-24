"""Vehicle health scoring and fault detection for Connected Fleet Telemetry.

Reads telemetry records through the existing database helpers in ``database.py``
and produces structured results aligned with the ``health_scores`` table and
the Flask dashboard API in ``app.py``.
"""

from __future__ import annotations

import argparse
import math
import sqlite3

from database import execute_query, fetch_all, fetch_one

# Valid sensor boundaries (aligned with simulator.py)
TEMP_MIN = 40.0
TEMP_MAX = 140.0
HEALTH_MIN = 0.0
HEALTH_MAX = 100.0
VOLTAGE_MIN = 10.5
VOLTAGE_MAX = 15.5
USAGE_MIN = 0.0

# Weighted contribution of each sensor reading (must sum to 1.0)
WEIGHT_ENGINE_HEALTH = 0.40
WEIGHT_TEMPERATURE = 0.30
WEIGHT_VOLTAGE = 0.20
WEIGHT_USAGE = 0.10

# Fault detection thresholds (aligned with simulator.py profiles)
TEMP_WARNING_LOW = 55.0
TEMP_NORMAL_LOW = 60.0
TEMP_NORMAL_HIGH = 96.0
TEMP_WARNING_HIGH = 98.0
TEMP_CRITICAL_HIGH = 115.0

VOLTAGE_CRITICAL_LOW = 11.8
VOLTAGE_WARNING_LOW = 12.6
VOLTAGE_NORMAL_LOW = 13.2
VOLTAGE_NORMAL_HIGH = 14.6
VOLTAGE_WARNING_HIGH = 14.7
VOLTAGE_CRITICAL_HIGH = 15.0

ENGINE_HEALTH_WARNING = 75.0
ENGINE_HEALTH_CRITICAL = 50.0

USAGE_NORMAL_MAX = 1500.0
USAGE_WARNING_HOURS = 3000.0

# Overall classification thresholds
SCORE_HEALTHY_MIN = 80.0
SCORE_WARNING_MIN = 55.0

STATUS_HEALTHY = "Healthy"
STATUS_WARNING = "Warning"
STATUS_CRITICAL = "Critical"
STATUS_UNKNOWN = "Unknown"


def get_latest_telemetry(vehicle_id: str) -> dict | None:
    """Fetch the most recent telemetry row for a vehicle from SQLite."""
    cleaned_id = _clean_vehicle_id(vehicle_id)
    row = fetch_one(
        """
        SELECT id, vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours, recorded_at
        FROM telemetry
        WHERE vehicle_id = ?
        ORDER BY datetime(recorded_at) DESC, id DESC
        LIMIT 1
        """,
        (cleaned_id,),
    )
    if row is None:
        return None
    return dict(row)


def get_telemetry_history(vehicle_id: str, limit: int = 20) -> list[dict]:
    """Fetch recent telemetry rows for a vehicle, ordered newest first."""
    cleaned_id = _clean_vehicle_id(vehicle_id)
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer.")

    rows = fetch_all(
        """
        SELECT id, vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours, recorded_at
        FROM telemetry
        WHERE vehicle_id = ?
        ORDER BY datetime(recorded_at) DESC, id DESC
        LIMIT ?
        """,
        (cleaned_id, limit),
    )
    return [dict(row) for row in rows]


def get_health_history(vehicle_id: str, limit: int = 20) -> list[dict]:
    """Fetch recent saved health scores for a vehicle, ordered newest first."""
    cleaned_id = _clean_vehicle_id(vehicle_id)
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer.")

    rows = fetch_all(
        """
        SELECT id, vehicle_id, health_score, risk_level, recommendation, calculated_at
        FROM health_scores
        WHERE vehicle_id = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (cleaned_id, limit),
    )
    return [dict(row) for row in rows]


def calculate_component_scores(telemetry: dict) -> dict[str, float]:
    """Validate telemetry values and return individual 0-100 component scores."""
    values, errors = _parse_sensor_values(telemetry)
    if errors:
        raise ValueError("Invalid telemetry: " + "; ".join(errors))

    return {
        "engine_health": round(_score_engine_health(values["engine_health"]), 2),
        "engine_temperature": round(_score_temperature(values["engine_temperature"]), 2),
        "battery_voltage": round(_score_voltage(values["battery_voltage"]), 2),
        "usage_hours": round(_score_usage_hours(values["usage_hours"]), 2),
    }


def calculate_health_score(telemetry: dict) -> float:
    """Compute a weighted overall vehicle health score between 0.0 and 100.0."""
    components = calculate_component_scores(telemetry)
    score = (
        components["engine_health"] * WEIGHT_ENGINE_HEALTH
        + components["engine_temperature"] * WEIGHT_TEMPERATURE
        + components["battery_voltage"] * WEIGHT_VOLTAGE
        + components["usage_hours"] * WEIGHT_USAGE
    )
    return round(_clamp(score, HEALTH_MIN, HEALTH_MAX), 2)


def detect_faults(telemetry: dict) -> list[dict]:
    """Detect thermal faults, battery faults, abnormal engine health, and high usage.

    Missing or invalid individual fields are skipped safely without raising.
    """
    if not isinstance(telemetry, dict):
        return []

    values, _errors = _parse_sensor_values(telemetry)
    faults: list[dict] = []

    temperature = values.get("engine_temperature")
    if temperature is not None:
        if temperature >= TEMP_CRITICAL_HIGH:
            faults.append(
                _make_fault(
                    fault_type="thermal_fault",
                    severity=STATUS_CRITICAL,
                    metric="engine_temperature",
                    value=temperature,
                    threshold=TEMP_CRITICAL_HIGH,
                    message=(
                        f"Engine temperature is critically high "
                        f"({temperature:.1f} °C >= {TEMP_CRITICAL_HIGH:.1f} °C)."
                    ),
                )
            )
        elif temperature >= TEMP_WARNING_HIGH:
            faults.append(
                _make_fault(
                    fault_type="thermal_fault",
                    severity=STATUS_WARNING,
                    metric="engine_temperature",
                    value=temperature,
                    threshold=TEMP_WARNING_HIGH,
                    message=(
                        f"Engine temperature is elevated "
                        f"({temperature:.1f} °C >= {TEMP_WARNING_HIGH:.1f} °C)."
                    ),
                )
            )
        elif temperature <= TEMP_WARNING_LOW:
            faults.append(
                _make_fault(
                    fault_type="thermal_fault",
                    severity=STATUS_WARNING,
                    metric="engine_temperature",
                    value=temperature,
                    threshold=TEMP_WARNING_LOW,
                    message=(
                        f"Engine temperature is abnormally low "
                        f"({temperature:.1f} °C <= {TEMP_WARNING_LOW:.1f} °C)."
                    ),
                )
            )

    voltage = values.get("battery_voltage")
    if voltage is not None:
        if voltage <= VOLTAGE_CRITICAL_LOW:
            faults.append(
                _make_fault(
                    fault_type="battery_fault",
                    severity=STATUS_CRITICAL,
                    metric="battery_voltage",
                    value=voltage,
                    threshold=VOLTAGE_CRITICAL_LOW,
                    message=(
                        f"Battery voltage is critically low "
                        f"({voltage:.2f} V <= {VOLTAGE_CRITICAL_LOW:.2f} V)."
                    ),
                )
            )
        elif voltage <= VOLTAGE_WARNING_LOW:
            faults.append(
                _make_fault(
                    fault_type="battery_fault",
                    severity=STATUS_WARNING,
                    metric="battery_voltage",
                    value=voltage,
                    threshold=VOLTAGE_WARNING_LOW,
                    message=(
                        f"Battery voltage is low "
                        f"({voltage:.2f} V <= {VOLTAGE_WARNING_LOW:.2f} V)."
                    ),
                )
            )
        elif voltage >= VOLTAGE_CRITICAL_HIGH:
            faults.append(
                _make_fault(
                    fault_type="battery_fault",
                    severity=STATUS_CRITICAL,
                    metric="battery_voltage",
                    value=voltage,
                    threshold=VOLTAGE_CRITICAL_HIGH,
                    message=(
                        f"Battery voltage indicates severe overcharging "
                        f"({voltage:.2f} V >= {VOLTAGE_CRITICAL_HIGH:.2f} V)."
                    ),
                )
            )
        elif voltage >= VOLTAGE_WARNING_HIGH:
            faults.append(
                _make_fault(
                    fault_type="battery_fault",
                    severity=STATUS_WARNING,
                    metric="battery_voltage",
                    value=voltage,
                    threshold=VOLTAGE_WARNING_HIGH,
                    message=(
                        f"Battery voltage is above normal charging range "
                        f"({voltage:.2f} V >= {VOLTAGE_WARNING_HIGH:.2f} V)."
                    ),
                )
            )

    engine_health = values.get("engine_health")
    if engine_health is not None:
        if engine_health <= ENGINE_HEALTH_CRITICAL:
            faults.append(
                _make_fault(
                    fault_type="engine_condition",
                    severity=STATUS_CRITICAL,
                    metric="engine_health",
                    value=engine_health,
                    threshold=ENGINE_HEALTH_CRITICAL,
                    message=(
                        f"Engine health is critically degraded "
                        f"({engine_health:.2f}% <= {ENGINE_HEALTH_CRITICAL:.1f}%)."
                    ),
                )
            )
        elif engine_health <= ENGINE_HEALTH_WARNING:
            faults.append(
                _make_fault(
                    fault_type="engine_condition",
                    severity=STATUS_WARNING,
                    metric="engine_health",
                    value=engine_health,
                    threshold=ENGINE_HEALTH_WARNING,
                    message=(
                        f"Engine health is below normal "
                        f"({engine_health:.2f}% <= {ENGINE_HEALTH_WARNING:.1f}%)."
                    ),
                )
            )

    usage_hours = values.get("usage_hours")
    if usage_hours is not None and usage_hours >= USAGE_WARNING_HOURS:
        faults.append(
            _make_fault(
                fault_type="high_usage",
                severity=STATUS_WARNING,
                metric="usage_hours",
                value=usage_hours,
                threshold=USAGE_WARNING_HOURS,
                message=(
                    f"Vehicle usage hours exceed scheduled service threshold "
                    f"({usage_hours:.1f} h >= {USAGE_WARNING_HOURS:.1f} h)."
                ),
            )
        )

    return faults


def classify_condition(health_score: float, faults: list[dict] | None = None) -> str:
    """Classify overall vehicle condition as Healthy, Warning, or Critical.

    Critical faults always escalate the vehicle to Critical, and warning faults
    escalate a Healthy score to Warning so active faults are never masked by
    other normal sensors.
    """
    if not isinstance(health_score, (int, float)) or isinstance(health_score, bool) or not math.isfinite(health_score):
        raise ValueError("health_score must be a finite number.")

    active_faults = faults or []
    severities = {str(fault.get("severity", "")).strip().lower() for fault in active_faults}

    if health_score < SCORE_WARNING_MIN or "critical" in severities:
        return STATUS_CRITICAL
    if health_score < SCORE_HEALTHY_MIN or "warning" in severities:
        return STATUS_WARNING
    return STATUS_HEALTHY


def build_recommendation(status: str, faults: list[dict]) -> str:
    """Create a concise maintenance recommendation based on status and faults."""
    if status == STATUS_UNKNOWN:
        return "No valid telemetry available; verify vehicle sensor feed."
    if not faults:
        if status == STATUS_HEALTHY:
            return "Vehicle is operating normally. Continue routine monitoring."
        return "Schedule a preventive inspection during the next service window."

    fault_types = {str(fault.get("fault_type", "")).strip().lower() for fault in faults}
    actions: list[str] = []

    if "thermal_fault" in fault_types:
        actions.append("inspect cooling system, coolant level, and radiator fan")
    if "battery_fault" in fault_types:
        actions.append("test battery charge state and alternator output")
    if "engine_condition" in fault_types:
        actions.append("run engine diagnostics and check for mechanical wear")
    if "high_usage" in fault_types:
        actions.append("schedule interval maintenance service")

    prefix = "Immediate action required:" if status == STATUS_CRITICAL else "Maintenance recommended:"
    return f"{prefix} {'; '.join(actions)}."


def evaluate_telemetry(
    telemetry: dict | None,
    vehicle_id: str | None = None,
) -> dict:
    """Safely evaluate one telemetry reading into a structured health report."""
    resolved_id = (
        vehicle_id.strip()
        if isinstance(vehicle_id, str) and vehicle_id.strip()
        else (
            str(telemetry.get("vehicle_id", "")).strip()
            if isinstance(telemetry, dict)
            else ""
        )
    )

    if not isinstance(telemetry, dict):
        return _unknown_result(resolved_id, "No telemetry reading found.")

    values, errors = _parse_sensor_values(telemetry)
    if errors:
        return _unknown_result(
            resolved_id,
            "Invalid telemetry: " + "; ".join(errors),
            telemetry=telemetry,
        )

    component_scores = {
        "engine_health": round(_score_engine_health(values["engine_health"]), 2),
        "engine_temperature": round(_score_temperature(values["engine_temperature"]), 2),
        "battery_voltage": round(_score_voltage(values["battery_voltage"]), 2),
        "usage_hours": round(_score_usage_hours(values["usage_hours"]), 2),
    }
    health_score = round(
        _clamp(
            component_scores["engine_health"] * WEIGHT_ENGINE_HEALTH
            + component_scores["engine_temperature"] * WEIGHT_TEMPERATURE
            + component_scores["battery_voltage"] * WEIGHT_VOLTAGE
            + component_scores["usage_hours"] * WEIGHT_USAGE,
            HEALTH_MIN,
            HEALTH_MAX,
        ),
        2,
    )
    faults = detect_faults(telemetry)
    status = classify_condition(health_score, faults)
    recommendation = build_recommendation(status, faults)

    return {
        "vehicle_id": resolved_id,
        "health_score": health_score,
        "status": status,
        "risk_level": status,
        "recommendation": recommendation,
        "faults": faults,
        "component_scores": component_scores,
        "telemetry": {
            "engine_temperature": values["engine_temperature"],
            "engine_health": values["engine_health"],
            "battery_voltage": values["battery_voltage"],
            "usage_hours": values["usage_hours"],
            "recorded_at": telemetry.get("recorded_at"),
        },
        "error": None,
    }


def evaluate_vehicle_health(vehicle_id: str) -> dict:
    """Load the latest telemetry from SQLite and evaluate a vehicle's health."""
    cleaned_id = _clean_vehicle_id(vehicle_id)
    latest = get_latest_telemetry(cleaned_id)
    return evaluate_telemetry(latest, vehicle_id=cleaned_id)


def save_health_score(result: dict) -> int:
    """Persist a valid evaluation result into the existing health_scores table."""
    if not isinstance(result, dict):
        raise ValueError("result must be a dictionary.")

    vehicle_id = _clean_vehicle_id(str(result.get("vehicle_id", "")))
    health_score = result.get("health_score")
    risk_level = result.get("risk_level") or result.get("status")
    recommendation = result.get("recommendation", "")

    if (
        not isinstance(health_score, (int, float))
        or isinstance(health_score, bool)
        or not math.isfinite(health_score)
        or not (HEALTH_MIN <= health_score <= HEALTH_MAX)
    ):
        raise ValueError("Cannot save a health result without a valid health_score in [0, 100].")
    if not isinstance(risk_level, str) or not risk_level.strip():
        raise ValueError("Cannot save a health result without a risk_level.")

    return execute_query(
        """
        INSERT INTO health_scores (
            vehicle_id,
            health_score,
            risk_level,
            recommendation
        ) VALUES (?, ?, ?, ?)
        """,
        (vehicle_id, round(float(health_score), 2), risk_level.strip(), str(recommendation)),
    )


def evaluate_all_vehicles(save: bool = False) -> list[dict]:
    """Evaluate health for all active registered vehicles using SQLite data."""
    rows = fetch_all(
        """
        SELECT vehicle_id, vehicle_model, registration_number, status
        FROM vehicles
        WHERE LOWER(COALESCE(status, '')) = 'active'
        ORDER BY vehicle_id
        """
    )
    results: list[dict] = []
    for row in rows:
        vehicle_id = str(row["vehicle_id"]).strip()
        if not vehicle_id:
            continue
        result = evaluate_vehicle_health(vehicle_id)
        result["vehicle_model"] = row["vehicle_model"]
        if save and result["health_score"] is not None:
            try:
                result["health_score_id"] = save_health_score(result)
            except (sqlite3.Error, ValueError) as exc:
                result["save_error"] = str(exc)
        results.append(result)
    return results


# ---------------------------------------------------------------------------
# Internal Scoring & Validation Helpers
# ---------------------------------------------------------------------------


def _score_engine_health(engine_health: float) -> float:
    return _clamp(engine_health, HEALTH_MIN, HEALTH_MAX)


def _score_temperature(temperature: float) -> float:
    if temperature < TEMP_NORMAL_LOW:
        return _interpolate(temperature, TEMP_MIN, TEMP_NORMAL_LOW, 60.0, 100.0)
    if temperature <= TEMP_NORMAL_HIGH:
        return 100.0
    if temperature <= 105.0:
        return _interpolate(temperature, TEMP_NORMAL_HIGH, 105.0, 100.0, 65.0)
    if temperature <= TEMP_CRITICAL_HIGH:
        return _interpolate(temperature, 105.0, TEMP_CRITICAL_HIGH, 65.0, 25.0)
    return _interpolate(temperature, TEMP_CRITICAL_HIGH, TEMP_MAX, 25.0, 0.0)


def _score_voltage(voltage: float) -> float:
    if VOLTAGE_NORMAL_LOW <= voltage <= VOLTAGE_NORMAL_HIGH:
        return 100.0
    if voltage > VOLTAGE_NORMAL_HIGH:
        return _interpolate(voltage, VOLTAGE_NORMAL_HIGH, VOLTAGE_MAX, 100.0, 40.0)
    if voltage >= 12.4:
        return _interpolate(voltage, 12.4, VOLTAGE_NORMAL_LOW, 75.0, 100.0)
    if voltage >= VOLTAGE_CRITICAL_LOW:
        return _interpolate(voltage, VOLTAGE_CRITICAL_LOW, 12.4, 35.0, 75.0)
    return _interpolate(voltage, VOLTAGE_MIN, VOLTAGE_CRITICAL_LOW, 0.0, 35.0)


def _score_usage_hours(usage_hours: float) -> float:
    if usage_hours <= USAGE_NORMAL_MAX:
        return 100.0
    if usage_hours <= USAGE_WARNING_HOURS:
        return _interpolate(usage_hours, USAGE_NORMAL_MAX, USAGE_WARNING_HOURS, 100.0, 80.0)
    if usage_hours <= 6000.0:
        return _interpolate(usage_hours, USAGE_WARNING_HOURS, 6000.0, 80.0, 40.0)
    if usage_hours <= 10000.0:
        return _interpolate(usage_hours, 6000.0, 10000.0, 40.0, 10.0)
    return 10.0


def _parse_sensor_values(telemetry: dict) -> tuple[dict[str, float], list[str]]:
    if not isinstance(telemetry, dict):
        return {}, ["telemetry record must be a dictionary"]

    specs = (
        ("engine_temperature", TEMP_MIN, TEMP_MAX),
        ("engine_health", HEALTH_MIN, HEALTH_MAX),
        ("battery_voltage", VOLTAGE_MIN, VOLTAGE_MAX),
        ("usage_hours", USAGE_MIN, math.inf),
    )
    parsed: dict[str, float] = {}
    errors: list[str] = []

    for field, lower, upper in specs:
        raw = telemetry.get(field)
        if raw is None:
            errors.append(f"missing '{field}'")
            continue
        if isinstance(raw, bool):
            errors.append(f"invalid '{field}' ({raw!r})")
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            errors.append(f"non-numeric '{field}' ({raw!r})")
            continue
        if not math.isfinite(value):
            errors.append(f"non-finite '{field}' ({raw!r})")
            continue
        if not (lower <= value <= upper):
            bound_text = f">= {lower}" if math.isinf(upper) else f"in [{lower}, {upper}]"
            errors.append(f"out-of-range '{field}' ({value}, expected {bound_text})")
            continue
        parsed[field] = value

    return parsed, errors


def _make_fault(
    fault_type: str,
    severity: str,
    metric: str,
    value: float,
    threshold: float,
    message: str,
) -> dict:
    return {
        "fault_type": fault_type,
        "severity": severity,
        "metric": metric,
        "value": value,
        "threshold": threshold,
        "message": message,
    }


def _unknown_result(
    vehicle_id: str,
    error_message: str,
    telemetry: dict | None = None,
) -> dict:
    return {
        "vehicle_id": vehicle_id,
        "health_score": None,
        "status": STATUS_UNKNOWN,
        "risk_level": STATUS_UNKNOWN,
        "recommendation": build_recommendation(STATUS_UNKNOWN, []),
        "faults": [],
        "component_scores": {},
        "telemetry": dict(telemetry) if isinstance(telemetry, dict) else None,
        "error": error_message,
    }


def _clean_vehicle_id(vehicle_id: str) -> str:
    if not isinstance(vehicle_id, str) or not vehicle_id.strip():
        raise ValueError("vehicle_id is required.")
    return vehicle_id.strip()


def _interpolate(
    value: float,
    start_x: float,
    end_x: float,
    start_y: float,
    end_y: float,
) -> float:
    if end_x == start_x:
        return end_y
    ratio = (value - start_x) / (end_x - start_x)
    return start_y + (end_y - start_y) * ratio


def _clamp(value: float, lower: float, upper: float) -> float:
    if not math.isfinite(value):
        return lower
    return min(max(value, lower), upper)


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate vehicle health from SQLite telemetry.")
    parser.add_argument(
        "--save",
        action="store_true",
        help="Persist valid health scores into the health_scores table.",
    )
    args = parser.parse_args()

    results = evaluate_all_vehicles(save=args.save)
    if not results:
        print("No active vehicles are registered.")
        return

    for result in results:
        score = f"{result['health_score']:6.2f}" if result["health_score"] is not None else "   N/A"
        fault_names = ", ".join(fault["fault_type"] for fault in result["faults"]) or "none"
        print(
            f"  {result['vehicle_id']:<12} {result['status']:<9} "
            f"score {score}  faults: {fault_names}"
        )
        if result["error"]:
            print(f"    note: {result['error']}")
        else:
            print(f"    recommendation: {result['recommendation']}")


if __name__ == "__main__":
    main()
