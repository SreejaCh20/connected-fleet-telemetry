"""Simulated sensor readings for registered fleet vehicles.

Readings are stored in the existing telemetry table. Health scores and alerts
are intentionally left for later modules.
"""

import argparse
import random
import sqlite3
import time
from datetime import datetime, timezone

from database import execute_query, fetch_all, fetch_one

MIN_SAMPLE_GAP_SECONDS = 1.0
DEFAULT_INTERVAL_SECONDS = 30.0

TEMP_MIN = 40.0
TEMP_MAX = 140.0
HEALTH_MIN = 0.0
HEALTH_MAX = 100.0
VOLTAGE_MIN = 10.5
VOLTAGE_MAX = 15.5
USAGE_MIN = 0.0

PROFILES = ("healthy", "thermal_fault", "battery_fault")


def fault_profile(vehicle_id: str) -> str:
    """Assign a stable operating profile from the vehicle ID."""
    bucket = sum(ord(character) for character in vehicle_id) % len(PROFILES)
    return PROFILES[bucket]


def generate_telemetry(vehicle_id: str, previous: dict | None = None) -> dict:
    """Build one realistic sensor reading for a vehicle.

    A thermal-fault profile raises engine temperature and lowers engine health
    on each new sample. A battery-fault profile lets voltage sag. Healthy
    vehicles stay inside normal operating bands. Usage hours never decrease.
    """
    cleaned_id = str(vehicle_id).strip()
    if not cleaned_id:
        raise ValueError("vehicle_id is required.")

    profile = fault_profile(cleaned_id)
    elapsed = _elapsed_seconds(previous)
    prior = previous or {}

    if profile == "thermal_fault":
        temperature = _next_fault_temperature(prior.get("engine_temperature"), elapsed)
        health = _next_fault_health(prior.get("engine_health"), elapsed)
        voltage = _next_healthy_voltage(prior.get("battery_voltage"))
    elif profile == "battery_fault":
        temperature = _next_healthy_temperature(prior.get("engine_temperature"))
        health = _next_wearing_health(prior.get("engine_health"), elapsed)
        voltage = _next_weak_voltage(prior.get("battery_voltage"), elapsed)
    else:
        temperature = _next_healthy_temperature(prior.get("engine_temperature"))
        health = _next_healthy_health(prior.get("engine_health"))
        voltage = _next_healthy_voltage(prior.get("battery_voltage"))

    usage_hours = _next_usage_hours(prior.get("usage_hours"), elapsed)

    reading = {
        "vehicle_id": cleaned_id,
        "profile": profile,
        "engine_temperature": round(_clamp(temperature, TEMP_MIN, TEMP_MAX), 1),
        "engine_health": round(_clamp(health, HEALTH_MIN, HEALTH_MAX), 1),
        "battery_voltage": round(_clamp(voltage, VOLTAGE_MIN, VOLTAGE_MAX), 2),
        "usage_hours": round(max(usage_hours, USAGE_MIN), 3),
    }
    if not _is_valid_reading(reading):
        raise ValueError(f"Generated reading for '{cleaned_id}' is outside the allowed sensor ranges.")
    return reading


def simulate_all_vehicles() -> list[dict]:
    """Generate and store one new reading for every active vehicle."""
    try:
        vehicles = fetch_all(
            """
            SELECT vehicle_id, vehicle_model, registration_number, status
            FROM vehicles
            WHERE LOWER(COALESCE(status, '')) = 'active'
            ORDER BY vehicle_id
            """
        )
    except sqlite3.Error as exc:
        print(f"Database error while loading vehicles: {exc}")
        raise

    if not vehicles:
        print("No active vehicles are registered.")
        return []

    stored: list[dict] = []
    print(f"Simulating telemetry for {len(vehicles)} active vehicle(s).")
    for vehicle in vehicles:
        vehicle_id = str(vehicle["vehicle_id"]).strip()
        if not vehicle_id:
            print("Skipped a vehicle with a blank vehicle_id.")
            continue
        try:
            previous = _latest_telemetry(vehicle_id)
            if previous is not None and _is_too_recent(previous):
                print(f"Skipped {vehicle_id}: a reading was stored less than {MIN_SAMPLE_GAP_SECONDS:.0f}s ago.")
                continue

            reading = generate_telemetry(vehicle_id, previous)
            if previous is not None and _is_duplicate_reading(reading, previous):
                print(f"Skipped {vehicle_id}: reading duplicates the latest sample.")
                continue

            _insert_telemetry(reading)
            stored.append(reading)
            _print_reading(reading, vehicle["vehicle_model"])
        except (sqlite3.Error, ValueError) as exc:
            print(f"Could not store telemetry for {vehicle_id}: {exc}")

    print(f"Stored {len(stored)} telemetry reading(s).")
    return stored


def run_continuously(interval_seconds: float = DEFAULT_INTERVAL_SECONDS) -> None:
    """Store a fresh reading for every active vehicle on a repeating interval."""
    interval = float(interval_seconds)
    if interval < MIN_SAMPLE_GAP_SECONDS:
        raise ValueError(
            f"interval_seconds must be at least {MIN_SAMPLE_GAP_SECONDS:.0f} so samples are not duplicated."
        )

    print(f"Continuous simulator started. Interval: {interval:.0f}s. Press Ctrl+C to stop.")
    try:
        while True:
            try:
                simulate_all_vehicles()
            except sqlite3.Error as exc:
                print(f"Database error during simulation cycle: {exc}")
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nSimulator stopped.")


def _latest_telemetry(vehicle_id: str) -> dict | None:
    row = fetch_one(
        """
        SELECT vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours, recorded_at
        FROM telemetry
        WHERE vehicle_id = ?
        ORDER BY datetime(recorded_at) DESC, id DESC
        LIMIT 1
        """,
        (vehicle_id,),
    )
    if row is None:
        return None
    return dict(row)


def _insert_telemetry(reading: dict) -> None:
    execute_query(
        """
        INSERT INTO telemetry (
            vehicle_id,
            engine_temperature,
            engine_health,
            battery_voltage,
            usage_hours
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            reading["vehicle_id"],
            reading["engine_temperature"],
            reading["engine_health"],
            reading["battery_voltage"],
            reading["usage_hours"],
        ),
    )


def _elapsed_seconds(previous: dict | None) -> float:
    if not previous or not previous.get("recorded_at"):
        return MIN_SAMPLE_GAP_SECONDS
    recorded_at = _parse_timestamp(previous["recorded_at"])
    if recorded_at is None:
        return MIN_SAMPLE_GAP_SECONDS
    elapsed = (_utc_now() - recorded_at).total_seconds()
    return max(elapsed, 0.0)


def _is_too_recent(previous: dict) -> bool:
    return _elapsed_seconds(previous) < MIN_SAMPLE_GAP_SECONDS


def _is_duplicate_reading(reading: dict, previous: dict) -> bool:
    try:
        return (
            float(reading["engine_temperature"]) == round(float(previous["engine_temperature"]), 1)
            and float(reading["engine_health"]) == round(float(previous["engine_health"]), 1)
            and float(reading["battery_voltage"]) == round(float(previous["battery_voltage"]), 2)
            and float(reading["usage_hours"]) == round(float(previous["usage_hours"]), 3)
        )
    except (TypeError, ValueError):
        return False


def _is_valid_reading(reading: dict) -> bool:
    try:
        temperature = float(reading["engine_temperature"])
        health = float(reading["engine_health"])
        voltage = float(reading["battery_voltage"])
        usage_hours = float(reading["usage_hours"])
    except (KeyError, TypeError, ValueError):
        return False

    return (
        TEMP_MIN <= temperature <= TEMP_MAX
        and HEALTH_MIN <= health <= HEALTH_MAX
        and VOLTAGE_MIN <= voltage <= VOLTAGE_MAX
        and usage_hours >= USAGE_MIN
        and all(value == value for value in (temperature, health, voltage, usage_hours))
    )


def _next_healthy_temperature(previous: float | None) -> float:
    if previous is None:
        return random.uniform(86.0, 96.0)
    return float(previous) + (92.0 - float(previous)) * 0.35 + random.uniform(-0.8, 0.8)


def _next_fault_temperature(previous: float | None, elapsed: float) -> float:
    if previous is None:
        return random.uniform(100.0, 108.0)
    step = random.uniform(0.8, 1.8)
    if elapsed > 30:
        step += min((elapsed - 30) * 0.03, 8.0)
    return float(previous) + step + random.uniform(-0.15, 0.25)


def _next_healthy_health(previous: float | None) -> float:
    if previous is None:
        return random.uniform(94.0, 99.0)
    return min(99.5, float(previous) + random.uniform(-0.15, 0.05))


def _next_fault_health(previous: float | None, elapsed: float) -> float:
    if previous is None:
        return random.uniform(72.0, 84.0)
    drop = random.uniform(0.4, 1.0)
    if elapsed > 30:
        drop += min((elapsed - 30) * 0.01, 5.0)
    return float(previous) - drop


def _next_wearing_health(previous: float | None, elapsed: float) -> float:
    if previous is None:
        return random.uniform(82.0, 92.0)
    drop = random.uniform(0.1, 0.3)
    if elapsed > 30:
        drop += min((elapsed - 30) * 0.004, 2.0)
    return float(previous) - drop


def _next_healthy_voltage(previous: float | None) -> float:
    if previous is None:
        return random.uniform(13.5, 14.4)
    return float(previous) + (13.9 - float(previous)) * 0.3 + random.uniform(-0.08, 0.08)


def _next_weak_voltage(previous: float | None, elapsed: float) -> float:
    if previous is None:
        return random.uniform(12.0, 12.45)
    drop = random.uniform(0.03, 0.08)
    if elapsed > 30:
        drop += min((elapsed - 30) * 0.001, 0.4)
    return float(previous) - drop + random.uniform(-0.02, 0.02)


def _next_usage_hours(previous: float | None, elapsed: float) -> float:
    if previous is None:
        return random.uniform(180.0, 2800.0)
    added = max(elapsed, MIN_SAMPLE_GAP_SECONDS) / 3600.0 * random.uniform(0.5, 1.0)
    return float(previous) + max(added, 0.001)


def _clamp(value: float, lower: float, upper: float) -> float:
    if value != value:  # NaN
        return lower
    return min(max(value, lower), upper)


def _parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _print_reading(reading: dict, vehicle_model: str | None) -> None:
    model = vehicle_model or "Unknown model"
    print(
        f"  {reading['vehicle_id']:<12} {model:<24} {reading['profile']:<14} "
        f"temp {reading['engine_temperature']:6.1f} °C  "
        f"health {reading['engine_health']:5.1f}%  "
        f"battery {reading['battery_voltage']:5.2f} V  "
        f"usage {reading['usage_hours']:8.3f} h"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate simulated fleet sensor readings.")
    parser.add_argument(
        "--interval",
        type=float,
        help="Run continuously and store a new sample every N seconds.",
    )
    args = parser.parse_args()
    if args.interval is None:
        simulate_all_vehicles()
        return
    run_continuously(args.interval)


if __name__ == "__main__":
    main()
