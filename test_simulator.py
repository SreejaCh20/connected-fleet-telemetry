"""Unit tests for generator-based telemetry simulation in simulator.py.

Uses an isolated temporary SQLite database so existing fleet.db data is never
modified or polluted during testing.
"""

import inspect
import os
import random
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import database
import simulator


def _timestamp_ago(seconds: float) -> str:
    ts = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    return ts.strftime("%Y-%m-%d %H:%M:%S")


def _vehicle_ids_by_profile() -> dict[str, str]:
    found: dict[str, str] = {}
    for index in range(100):
        vehicle_id = f"TST-{index:03d}"
        profile = simulator.fault_profile(vehicle_id)
        found.setdefault(profile, vehicle_id)
        if len(found) == len(simulator.PROFILES):
            break
    return found


class SimulatorGeneratorTests(unittest.TestCase):
    def setUp(self) -> None:
        random.seed(42)

    def test_generator_functions_use_yield(self) -> None:
        self.assertTrue(inspect.isgeneratorfunction(simulator.telemetry_generator))
        self.assertTrue(inspect.isgeneratorfunction(simulator.continuous_telemetry_generator))

    def test_invalid_interval_rejected_immediately(self) -> None:
        for bad in (0, 0.5, -5, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                simulator.run_continuously(bad)

    def test_invalid_reading_rejected(self) -> None:
        valid = {
            "engine_temperature": 90.0,
            "engine_health": 95.0,
            "battery_voltage": 13.8,
            "usage_hours": 100.0,
        }
        self.assertTrue(simulator._is_valid_reading(valid))
        self.assertFalse(simulator._is_valid_reading({**valid, "engine_temperature": 140.1}))
        self.assertFalse(simulator._is_valid_reading({**valid, "engine_health": -0.1}))
        self.assertFalse(simulator._is_valid_reading({**valid, "battery_voltage": 10.4}))
        self.assertFalse(simulator._is_valid_reading({**valid, "usage_hours": -1.0}))
        self.assertFalse(simulator._is_valid_reading({**valid, "usage_hours": float("inf")}))
        self.assertFalse(simulator._is_valid_reading({**valid, "engine_temperature": float("nan")}))

    def test_thermal_fault_progression_is_gradual_at_5s_interval(self) -> None:
        thermal_id = _vehicle_ids_by_profile()["thermal_fault"]
        reading = simulator.generate_telemetry(thermal_id, None)
        start_temp = reading["engine_temperature"]
        start_health = reading["engine_health"]

        # Simulate 60 samples at 5-second intervals (5 minutes total).
        max_temp = start_temp
        for _ in range(60):
            previous = {**reading, "recorded_at": _timestamp_ago(5)}
            reading = simulator.generate_telemetry(thermal_id, previous)
            max_temp = max(max_temp, reading["engine_temperature"])
            self.assertTrue(simulator._is_valid_reading(reading))

        self.assertGreater(reading["engine_temperature"], start_temp)
        self.assertLess(max_temp, simulator.TEMP_MAX)
        self.assertLess(reading["engine_health"], start_health)
        self.assertGreater(reading["engine_health"], start_health - 10.0)

    def test_thermal_fault_eases_off_saturated_ceiling(self) -> None:
        thermal_id = _vehicle_ids_by_profile()["thermal_fault"]
        reading = {
            "vehicle_id": thermal_id,
            "profile": "thermal_fault",
            "engine_temperature": 140.0,
            "engine_health": 40.0,
            "battery_voltage": 13.8,
            "usage_hours": 1100.0,
        }

        temps = []
        for _ in range(40):
            previous = {**reading, "recorded_at": _timestamp_ago(5)}
            reading = simulator.generate_telemetry(thermal_id, previous)
            temps.append(reading["engine_temperature"])
            self.assertTrue(simulator._is_valid_reading(reading))

        self.assertLess(reading["engine_temperature"], 135.0)
        self.assertGreater(min(temps), 120.0)
        self.assertLess(max(temps), simulator.TEMP_MAX)

    def test_thermal_fault_health_does_not_stall_at_35_8_percent(self) -> None:
        thermal_id = _vehicle_ids_by_profile()["thermal_fault"]
        reading = {
            "vehicle_id": thermal_id,
            "profile": "thermal_fault",
            "engine_temperature": 127.4,
            "engine_health": 35.8,
            "battery_voltage": 13.9,
            "usage_hours": 1102.692,
        }

        health_values = [reading["engine_health"]]
        for _ in range(10):
            previous = {**reading, "recorded_at": _timestamp_ago(5)}
            reading = simulator.generate_telemetry(thermal_id, previous)
            health_values.append(reading["engine_health"])
            self.assertTrue(simulator._is_valid_reading(reading))

        self.assertLess(health_values[-1], health_values[0])
        self.assertTrue(all(b < a for a, b in zip(health_values, health_values[1:])))
        self.assertGreaterEqual(health_values[-1], simulator.HEALTH_MIN)

    def test_database_storage_and_continuous_generator(self) -> None:
        by_profile = _vehicle_ids_by_profile()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = os.path.join(tmpdir, "test_fleet.db")
            database.init_db(tmp_db)

            def db_execute(q, p=()):
                return database.execute_query(q, p, db_path=tmp_db)

            def db_all(q, p=()):
                return database.fetch_all(q, p, db_path=tmp_db)

            def db_one(q, p=()):
                return database.fetch_one(q, p, db_path=tmp_db)

            for prof, vid in by_profile.items():
                db_execute(
                    "INSERT INTO vehicles (vehicle_id, vehicle_model, registration_number, status) "
                    "VALUES (?, ?, ?, ?)",
                    (vid, f"Model-{prof}", f"REG-{vid}", "Active"),
                )
            db_execute(
                "INSERT INTO vehicles (vehicle_id, vehicle_model, registration_number, status) "
                "VALUES (?, ?, ?, ?)",
                ("TST-OFF", "Model-inactive", "REG-OFF", "Inactive"),
            )

            with (
                mock.patch.object(simulator, "execute_query", side_effect=db_execute),
                mock.patch.object(simulator, "fetch_all", side_effect=db_all),
                mock.patch.object(simulator, "fetch_one", side_effect=db_one),
            ):
                # Verify lazy generator output excludes inactive vehicles.
                gen = simulator.telemetry_generator()
                self.assertTrue(inspect.isgenerator(gen))
                yielded = [next(gen), *list(gen)]
                self.assertEqual({r["vehicle_id"] for r in yielded}, set(by_profile.values()))

                # Single cycle saves all 3 active vehicles.
                cycle1 = simulator.simulate_all_vehicles()
                self.assertEqual(len(cycle1), 3)
                self.assertEqual(db_one("SELECT COUNT(*) AS c FROM telemetry")["c"], 3)

                # Immediate retry skips duplicates / too-recent readings.
                # Pin _utc_now within 1s of cycle1's earliest whole-second SQLite
                # CURRENT_TIMESTAMP so the assertion cannot flake on a second rollover.
                earliest_ts = simulator._parse_timestamp(
                    db_one("SELECT MIN(recorded_at) AS ts FROM telemetry")["ts"]
                )
                self.assertIsNotNone(earliest_ts)
                with mock.patch.object(
                    simulator,
                    "_utc_now",
                    return_value=earliest_ts + timedelta(milliseconds=250),
                ):
                    skipped = simulator.simulate_all_vehicles()
                self.assertEqual(len(skipped), 0)
                self.assertEqual(db_one("SELECT COUNT(*) AS c FROM telemetry")["c"], 3)

                # Age timestamps and verify continuous_telemetry_generator drives run_continuously().
                db_execute("UPDATE telemetry SET recorded_at = datetime(recorded_at, '-60 seconds')")
                sleeps: list[float] = []

                def fake_sleep(seconds: float) -> None:
                    sleeps.append(seconds)
                    if len(sleeps) == 1:
                        db_execute("UPDATE telemetry SET recorded_at = datetime(recorded_at, '-5 seconds')")
                    else:
                        raise KeyboardInterrupt()

                with mock.patch.object(simulator.time, "sleep", side_effect=fake_sleep):
                    simulator.run_continuously(5.0)

                self.assertEqual(sleeps, [5.0, 5.0])
                self.assertEqual(db_one("SELECT COUNT(*) AS c FROM telemetry")["c"], 9)

                # Verify CLI defaults cleanly.
                with mock.patch.object(simulator, "run_continuously") as mock_run:
                    with mock.patch.object(sys, "argv", ["simulator.py", "--interval"]):
                        simulator.main()
                    mock_run.assert_called_once_with(30.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
