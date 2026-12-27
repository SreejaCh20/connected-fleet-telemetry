"""Simulated sensor readings for registered fleet vehicles.

Uses Python generators (``yield``) to stream sensor readings one at a time
into the existing SQLite telemetry table. Health scores and alerts are
intentionally left for later modules.
"""

from __future__ import annotations

import argparse
import math
import random
import sqlite3
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timezone

from database import execute_query, fetch_all, fetch_one

MIN_SAMPLE_GAP_SECONDS = 1.0
DEFAULT_INTERVAL_SECONDS = 30.0

TEMP_MIN = 40.0
TEMP_MAX = 140.0
THERMAL_FAULT_TARGET_TEMP = 126.0
HEALTH_MIN = 0.0
HEALTH_MAX = 100.0
VOLTAGE_MIN = 10.5
VOLTAGE_MAX = 15.5
USAGE_MIN = 0.0
MAX_ELAPSED_STEP_SECONDS = 300.0

PROFILES = ("healthy", "thermal_fault", "battery_fault")

_sim_lock = threading.Lock()
_cycle_lock = threading.Lock()
_stop_event = threading.Event()
_sim_thread: threading.Thread | None = None
_sim_state: dict[str, object] = {
    "interval_seconds": DEFAULT_INTERVAL_SECONDS,
    "started_at": None,
    "last_run_at": None,
    "last_stored_count": 0,
    "cycles_completed": 0,
    "last_error": None,
}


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
        health = _next_fault_health(prior.get("engine_health"), elapsed, temperature)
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
        "engine_health": round(_clamp(health, HEALTH_MIN, HEALTH_MAX), 2),
        "battery_voltage": round(_clamp(voltage, VOLTAGE_MIN, VOLTAGE_MAX), 2),
        "usage_hours": round(max(usage_hours, USAGE_MIN), 3),
    }
    if not _is_valid_reading(reading):
        raise ValueError(f"Generated reading for '{cleaned_id}' is outside the allowed sensor ranges.")
    return reading


def telemetry_generator(vehicles: list | None = None) -> Iterator[dict]:
    """Yield one valid, non-duplicate sensor reading at a time for active vehicles.

    Why a generator?
    A normal function builds a full list in memory and sends everything back at
    once with ``return``. A generator function uses ``yield`` instead: each time
    it reaches ``yield reading``, Python pauses this function, hands that single
    reading to the caller, and remembers the exact local state (such as the loop
    position). When the caller asks for the next item (via a ``for`` loop or
    ``next()``), execution resumes immediately after the ``yield`` line.
    """
    active_vehicles = _load_active_vehicles() if vehicles is None else vehicles
    if not active_vehicles:
        print("No active vehicles are registered.")
        return

    for vehicle in active_vehicles:
        vehicle_id = str(vehicle["vehicle_id"]).strip()
        if not vehicle_id:
            print("Skipped a vehicle with a blank vehicle_id.")
            continue
        try:
            previous = _latest_telemetry(vehicle_id)
            if previous is not None and _is_too_recent(previous):
                print(
                    f"Skipped {vehicle_id}: a reading was stored less than "
                    f"{MIN_SAMPLE_GAP_SECONDS:.0f}s ago."
                )
                continue

            reading = generate_telemetry(vehicle_id, previous)
            if previous is not None and _is_duplicate_reading(reading, previous):
                print(f"Skipped {vehicle_id}: reading duplicates the latest sample.")
                continue

            # Pause here and emit this single reading to the caller before
            # moving on to the next active vehicle.
            yield reading
        except (sqlite3.Error, ValueError) as exc:
            print(f"Could not generate telemetry for {vehicle_id}: {exc}")


def continuous_telemetry_generator(
    interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
) -> Iterator[dict]:
    """Continuously yield telemetry readings for active vehicles on an interval.

    This wraps ``telemetry_generator()`` in an infinite loop to mimic a live IoT
    data stream. Using ``yield from`` forwards each yielded reading directly to
    the caller one at a time, then sleeps for ``interval_seconds`` before
    re-querying active vehicles from SQLite for the next cycle.
    """
    interval = _validate_interval(interval_seconds)

    while True:
        try:
            # Delegate one reading at a time from the single-cycle generator.
            yield from telemetry_generator()
        except sqlite3.Error as exc:
            print(f"Database error during simulation cycle: {exc}")
        time.sleep(interval)


def simulate_all_vehicles() -> list[dict]:
    """Generate and store one new reading for every active vehicle."""
    vehicles = _load_active_vehicles()
    if not vehicles:
        print("No active vehicles are registered.")
        return []

    models = {
        str(vehicle["vehicle_id"]).strip(): vehicle["vehicle_model"]
        for vehicle in vehicles
    }
    stored: list[dict] = []
    print(f"Simulating telemetry for {len(vehicles)} active vehicle(s).")
    # Pull readings lazily from the generator and save each one as it arrives.
    for reading in telemetry_generator(vehicles=vehicles):
        vehicle_id = reading["vehicle_id"]
        try:
            _insert_telemetry(reading)
            stored.append(reading)
            _print_reading(reading, models.get(vehicle_id))
        except (sqlite3.Error, ValueError) as exc:
            print(f"Could not store telemetry for {vehicle_id}: {exc}")

    print(f"Stored {len(stored)} telemetry reading(s).")
    return stored


def run_continuously(interval_seconds: float = DEFAULT_INTERVAL_SECONDS) -> None:
    """Store a fresh reading for every active vehicle on a repeating interval."""
    interval = _validate_interval(interval_seconds)

    print(f"Continuous simulator started. Interval: {interval:.0f}s. Press Ctrl+C to stop.")
    stream = continuous_telemetry_generator(interval)
    try:
        # Each iteration requests the next reading, resuming the generator until
        # it yields a new value (sleeping between cycles inside the generator).
        for reading in stream:
            try:
                _insert_telemetry(reading)
                _print_reading(reading, _get_vehicle_model(reading["vehicle_id"]))
            except (sqlite3.Error, ValueError) as exc:
                print(f"Could not store telemetry for {reading['vehicle_id']}: {exc}")
    except KeyboardInterrupt:
        print("\nSimulator stopped.")
    finally:
        # Explicitly close the generator so resources stop cleanly on exit.
        stream.close()


def run_single_cycle_with_updates(evaluate_and_alert: bool = True) -> dict:
    """Run one telemetry cycle and optionally evaluate health scores and alerts.

    Reuses ``simulate_all_vehicles()`` (which pulls readings lazily from
    ``telemetry_generator()``), ``health_calculator`` for scoring, and
    ``alert_service`` for fault alert creation.
    """
    with _cycle_lock:
        stored = simulate_all_vehicles()
        evaluated_count = 0
        alerts_created = 0
        errors: list[str] = []

        if evaluate_and_alert and stored:
            import alert_service
            import app_aws
            import dynamodb
            import health_calculator

            for reading in stored:
                vehicle_id = reading["vehicle_id"]
                try:
                    result = health_calculator.evaluate_vehicle_health(vehicle_id)
                    if result.get("health_score") is not None:
                        health_calculator.save_health_score(result)
                        evaluated_count += 1
                        dynamodb.sync_health_safe(result)
                    created_alerts = alert_service.generate_alerts_for_result(result)
                    alerts_created += len(created_alerts)
                    for alert in created_alerts:
                        dynamodb.sync_alert_safe(alert)
                        if app_aws.is_aws_mode_enabled():
                            app_aws.send_critical_alert_notification(alert)
                except (sqlite3.Error, ValueError) as exc:
                    errors.append(f"{vehicle_id}: {exc}")
                    print(f"Could not evaluate/alert {vehicle_id}: {exc}")

        last_run_at = _utc_timestamp_str()
        cycle_error = "; ".join(errors) if errors else None
        with _sim_lock:
            _sim_state["cycles_completed"] = int(_sim_state["cycles_completed"]) + 1
            _sim_state["last_stored_count"] = len(stored)
            _sim_state["last_run_at"] = last_run_at
            _sim_state["last_error"] = cycle_error

        return {
            "stored_count": len(stored),
            "evaluated_count": evaluated_count,
            "alerts_created": alerts_created,
            "readings": stored,
            "last_run_at": last_run_at,
            "error": cycle_error,
        }


def get_simulation_status() -> dict:
    """Return thread-safe simulator status and latest readings for active vehicles."""
    with _sim_lock:
        running = _sim_thread is not None and _sim_thread.is_alive()
        snapshot = {
            "running": running,
            "interval_seconds": float(_sim_state["interval_seconds"]),
            "started_at": _sim_state["started_at"],
            "last_run_at": _sim_state["last_run_at"],
            "last_stored_count": int(_sim_state["last_stored_count"]),
            "cycles_completed": int(_sim_state["cycles_completed"]),
            "last_error": _sim_state["last_error"],
        }

    active_vehicle_count = 0
    latest_readings: list[dict] = []
    try:
        active_vehicles = _load_active_vehicles()
        active_vehicle_count = len(active_vehicles)
        for vehicle in active_vehicles:
            vehicle_id = str(vehicle["vehicle_id"]).strip()
            if not vehicle_id:
                continue
            latest = _latest_telemetry(vehicle_id)
            if latest is None:
                continue
            latest_readings.append(
                {
                    "vehicle_id": vehicle_id,
                    "vehicle_model": vehicle["vehicle_model"],
                    "profile": fault_profile(vehicle_id),
                    "engine_temperature": latest.get("engine_temperature"),
                    "engine_health": latest.get("engine_health"),
                    "battery_voltage": latest.get("battery_voltage"),
                    "usage_hours": latest.get("usage_hours"),
                    "recorded_at": latest.get("recorded_at"),
                }
            )
    except sqlite3.Error as exc:
        snapshot["last_error"] = str(exc)

    snapshot["active_vehicle_count"] = active_vehicle_count
    snapshot["latest_readings"] = latest_readings
    return snapshot


def _background_loop(interval_seconds: float, evaluate_and_alert: bool) -> None:
    """Single background worker loop controlled by ``_stop_event``."""
    global _sim_thread
    current_thread = threading.current_thread()
    try:
        while not _stop_event.is_set():
            try:
                run_single_cycle_with_updates(evaluate_and_alert=evaluate_and_alert)
            except Exception as exc:
                error_text = f"Background simulation cycle error: {exc}"
                print(error_text)
                with _sim_lock:
                    _sim_state["last_error"] = error_text
            if _stop_event.wait(interval_seconds):
                break
    finally:
        with _sim_lock:
            if _sim_thread is current_thread:
                _sim_thread = None
                _sim_state["started_at"] = None


def start_background_simulation(
    interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
    evaluate_and_alert: bool = True,
) -> dict:
    """Start the single-instance background simulation thread.

    If a simulation thread is already running, no duplicate thread is spawned
    and ``started`` is returned as ``False``.
    """
    global _sim_thread
    interval = _validate_interval(interval_seconds)

    already_running = False
    with _sim_lock:
        if _sim_thread is not None and _sim_thread.is_alive():
            already_running = True
        else:
            _stop_event.clear()
            _sim_state["interval_seconds"] = interval
            _sim_state["started_at"] = _utc_timestamp_str()
            _sim_state["last_error"] = None
            worker = threading.Thread(
                target=_background_loop,
                args=(interval, evaluate_and_alert),
                name="fleet-telemetry-simulator",
                daemon=True,
            )
            _sim_thread = worker
            worker.start()

    status = get_simulation_status()
    if already_running:
        return {
            **status,
            "started": False,
            "message": "Simulation is already running.",
        }
    return {
        **status,
        "started": True,
        "message": f"Simulation started (interval: {interval:g}s).",
    }


def stop_background_simulation(timeout: float = 5.0) -> dict:
    """Signal the background simulation thread to stop and wait for exit."""
    global _sim_thread
    with _sim_lock:
        worker = _sim_thread
        was_running = worker is not None and worker.is_alive()
        _stop_event.set()

    if worker is not None and worker.is_alive() and worker is not threading.current_thread():
        worker.join(timeout=timeout)

    with _sim_lock:
        still_running = worker is not None and worker.is_alive()
        if _sim_thread is worker and not still_running:
            _sim_thread = None
            _sim_state["started_at"] = None

    stopped = was_running and not still_running
    if stopped:
        message = "Simulation stopped."
    elif still_running:
        message = f"Simulation stop timed out after {timeout:g}s; worker thread is still running."
    else:
        message = "Simulation is not running."

    status = get_simulation_status()
    return {
        **status,
        "stopped": stopped,
        "message": message,
    }


def _validate_interval(interval_seconds: float) -> float:
    interval = float(interval_seconds)
    if not math.isfinite(interval) or interval < MIN_SAMPLE_GAP_SECONDS:
        raise ValueError(
            f"interval_seconds must be at least {MIN_SAMPLE_GAP_SECONDS:.0f} so samples are not duplicated."
        )
    return interval


def _load_active_vehicles() -> list:
    try:
        return fetch_all(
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


def _get_vehicle_model(vehicle_id: str) -> str | None:
    row = fetch_one(
        """
        SELECT vehicle_model
        FROM vehicles
        WHERE vehicle_id = ?
        """,
        (vehicle_id,),
    )
    if row is None:
        return None
    return row["vehicle_model"]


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
    # Mirror live telemetry into DynamoDB when AWS_MODE=aws (no-op in local mode).
    import dynamodb

    if dynamodb.is_enabled():
        dynamodb.sync_telemetry_safe(reading)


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
            and float(reading["engine_health"]) == round(float(previous["engine_health"]), 2)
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
        and all(math.isfinite(value) for value in (temperature, health, voltage, usage_hours))
    )


def _next_healthy_temperature(previous: float | None) -> float:
    if previous is None:
        return random.uniform(86.0, 96.0)
    return float(previous) + (92.0 - float(previous)) * 0.35 + random.uniform(-0.8, 0.8)


def _next_fault_temperature(previous: float | None, elapsed: float) -> float:
    """Gradually raise temperature toward an overheating plateau instead of pegging at TEMP_MAX.

    Changes are scaled by elapsed seconds so running at --interval 5 progresses
    at a realistic pace instead of climbing 6x faster than --interval 30.
    Once near or above the overheating plateau, small fluctuations simulate
    cooling-fan and load cycles rather than freezing at 140.0°C.
    """
    if previous is None:
        return random.uniform(98.0, 104.0)

    current = float(previous)
    dt = _bounded_elapsed(elapsed)
    if current < THERMAL_FAULT_TARGET_TEMP:
        gap = THERMAL_FAULT_TARGET_TEMP - current
        headroom = min(max(gap / 26.0, 0.15), 1.0)
        climb = dt * 0.025 * headroom
        jitter = random.uniform(-0.10, 0.15) * min(math.sqrt(dt / 5.0), 2.5)
        return min(current + climb + jitter, TEMP_MAX - 1.0)

    # Ease gently back toward the overheating band with realistic fluctuation
    # instead of remaining stuck flat at the hard sensor ceiling.
    pull = (THERMAL_FAULT_TARGET_TEMP - current) * min(0.08, dt * 0.01)
    jitter = random.uniform(-0.45, 0.45)
    return min(current + pull + jitter, TEMP_MAX - 0.5)


def _next_healthy_health(previous: float | None) -> float:
    if previous is None:
        return random.uniform(94.0, 99.0)
    return min(99.5, float(previous) + random.uniform(-0.15, 0.05))


def _next_fault_health(
    previous: float | None,
    elapsed: float,
    temperature: float | None = None,
) -> float:
    """Degrade engine health gradually based on elapsed time and thermal stress."""
    if previous is None:
        return random.uniform(74.0, 84.0)

    current = float(previous)
    dt = _bounded_elapsed(elapsed)
    thermal_factor = 1.25 if temperature is not None and temperature >= 120.0 else 1.0
    health_factor = 0.35 + 0.65 * (max(current, 0.0) / HEALTH_MAX)
    drop = dt * random.uniform(0.006, 0.012) * thermal_factor * health_factor
    return current - drop


def _next_wearing_health(previous: float | None, elapsed: float) -> float:
    if previous is None:
        return random.uniform(82.0, 92.0)
    dt = _bounded_elapsed(elapsed)
    drop = dt * random.uniform(0.002, 0.006)
    return float(previous) - drop


def _next_healthy_voltage(previous: float | None) -> float:
    if previous is None:
        return random.uniform(13.5, 14.4)
    return float(previous) + (13.9 - float(previous)) * 0.3 + random.uniform(-0.08, 0.08)


def _next_weak_voltage(previous: float | None, elapsed: float) -> float:
    if previous is None:
        return random.uniform(12.0, 12.45)
    dt = _bounded_elapsed(elapsed)
    drop = dt * random.uniform(0.0008, 0.0020)
    return float(previous) - drop + random.uniform(-0.015, 0.015)


def _bounded_elapsed(elapsed: float) -> float:
    return min(max(elapsed, MIN_SAMPLE_GAP_SECONDS), MAX_ELAPSED_STEP_SECONDS)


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


def _utc_timestamp_str() -> str:
    return _utc_now().strftime("%Y-%m-%d %H:%M:%S")


def _print_reading(reading: dict, vehicle_model: str | None) -> None:
    model = vehicle_model or "Unknown model"
    print(
        f"  {reading['vehicle_id']:<12} {model:<24} {reading['profile']:<14} "
        f"temp {reading['engine_temperature']:6.1f} °C  "
        f"health {reading['engine_health']:6.2f}%  "
        f"battery {reading['battery_voltage']:5.2f} V  "
        f"usage {reading['usage_hours']:8.3f} h"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate simulated fleet sensor readings.")
    parser.add_argument(
        "--interval",
        type=float,
        nargs="?",
        const=DEFAULT_INTERVAL_SECONDS,
        default=None,
        help=(
            "Run continuously and store a new sample every N seconds "
            f"(defaults to {DEFAULT_INTERVAL_SECONDS:.0f}s if no value is provided)."
        ),
    )
    args = parser.parse_args()
    if args.interval is None:
        simulate_all_vehicles()
        return
    try:
        run_continuously(args.interval)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
