"""Unit tests for health_calculator.py.

Uses an isolated temporary SQLite database so existing fleet.db records are
never modified during test runs.
"""

import os
import tempfile
import unittest
from unittest import mock

import database
import health_calculator


class HealthCalculatorTests(unittest.TestCase):
    def test_healthy_telemetry_scores_high_with_no_faults(self) -> None:
        telemetry = {
            "vehicle_id": "VH-001",
            "engine_temperature": 92.0,
            "engine_health": 96.5,
            "battery_voltage": 13.9,
            "usage_hours": 1100.0,
            "recorded_at": "2026-12-22 10:00:00",
        }
        result = health_calculator.evaluate_telemetry(telemetry)
        self.assertEqual(result["status"], "Healthy")
        self.assertEqual(result["risk_level"], "Healthy")
        self.assertGreaterEqual(result["health_score"], 95.0)
        self.assertEqual(result["faults"], [])
        self.assertIsNone(result["error"])

    def test_early_thermal_fault_escalates_to_warning(self) -> None:
        telemetry = {
            "vehicle_id": "VH-002",
            "engine_temperature": 102.0,
            "engine_health": 80.0,
            "battery_voltage": 13.9,
            "usage_hours": 900.0,
        }
        result = health_calculator.evaluate_telemetry(telemetry)
        self.assertEqual(result["status"], "Warning")
        self.assertTrue(
            any(
                f["fault_type"] == "thermal_fault" and f["severity"] == "Warning"
                for f in result["faults"]
            )
        )

    def test_severe_thermal_fault_and_low_engine_health_are_critical(self) -> None:
        telemetry = {
            "vehicle_id": "VH-003",
            "engine_temperature": 127.0,
            "engine_health": 30.92,
            "battery_voltage": 13.81,
            "usage_hours": 1117.432,
        }
        result = health_calculator.evaluate_telemetry(telemetry)
        self.assertEqual(result["status"], "Critical")
        self.assertLess(result["health_score"], 55.0)
        fault_map = {f["fault_type"]: f["severity"] for f in result["faults"]}
        self.assertEqual(fault_map["thermal_fault"], "Critical")
        self.assertEqual(fault_map["engine_condition"], "Critical")
        self.assertNotIn("battery_fault", fault_map)

    def test_low_battery_voltage_detects_warning_and_critical_faults(self) -> None:
        warning_telemetry = {
            "vehicle_id": "VH-004",
            "engine_temperature": 91.0,
            "engine_health": 88.0,
            "battery_voltage": 12.2,
            "usage_hours": 1600.0,
        }
        warning_result = health_calculator.evaluate_telemetry(warning_telemetry)
        self.assertEqual(warning_result["status"], "Warning")
        self.assertTrue(
            any(
                f["fault_type"] == "battery_fault" and f["severity"] == "Warning"
                for f in warning_result["faults"]
            )
        )

        critical_telemetry = {**warning_telemetry, "battery_voltage": 11.4}
        critical_result = health_calculator.evaluate_telemetry(critical_telemetry)
        self.assertEqual(critical_result["status"], "Critical")
        self.assertTrue(
            any(
                f["fault_type"] == "battery_fault" and f["severity"] == "Critical"
                for f in critical_result["faults"]
            )
        )

    def test_overcharging_battery_detected(self) -> None:
        telemetry = {
            "vehicle_id": "VH-005",
            "engine_temperature": 90.0,
            "engine_health": 95.0,
            "battery_voltage": 15.2,
            "usage_hours": 800.0,
        }
        result = health_calculator.evaluate_telemetry(telemetry)
        self.assertEqual(result["status"], "Critical")
        self.assertTrue(
            any(
                f["fault_type"] == "battery_fault" and f["severity"] == "Critical"
                for f in result["faults"]
            )
        )

    def test_high_usage_triggers_maintenance_warning(self) -> None:
        telemetry = {
            "vehicle_id": "VH-006",
            "engine_temperature": 91.0,
            "engine_health": 94.0,
            "battery_voltage": 13.9,
            "usage_hours": 3500.0,
        }
        result = health_calculator.evaluate_telemetry(telemetry)
        self.assertEqual(result["status"], "Warning")
        self.assertTrue(any(f["fault_type"] == "high_usage" for f in result["faults"]))

    def test_missing_and_invalid_telemetry_handled_safely(self) -> None:
        missing = health_calculator.evaluate_telemetry(None, vehicle_id="VH-MISS")
        self.assertEqual(missing["status"], "Unknown")
        self.assertIsNone(missing["health_score"])
        self.assertIsNotNone(missing["error"])

        invalid = {
            "vehicle_id": "VH-BAD",
            "engine_temperature": "hot",
            "engine_health": 150.0,
            "battery_voltage": float("nan"),
            "usage_hours": -10.0,
        }
        with self.assertRaises(ValueError):
            health_calculator.calculate_health_score(invalid)

        safe_invalid = health_calculator.evaluate_telemetry(invalid)
        self.assertEqual(safe_invalid["status"], "Unknown")
        self.assertIsNone(safe_invalid["health_score"])
        self.assertIn("Invalid telemetry", safe_invalid["error"])

        # detect_faults skips invalid fields and still checks valid ones.
        partial_faults = health_calculator.detect_faults(
            {"engine_temperature": 120.0, "battery_voltage": None}
        )
        self.assertEqual(len(partial_faults), 1)
        self.assertEqual(partial_faults[0]["fault_type"], "thermal_fault")

    def test_sqlite_read_evaluate_and_save_health_scores(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = os.path.join(tmpdir, "test_fleet.db")
            database.init_db(tmp_db)

            def db_execute(q, p=()):
                return database.execute_query(q, p, db_path=tmp_db)

            def db_all(q, p=()):
                return database.fetch_all(q, p, db_path=tmp_db)

            def db_one(q, p=()):
                return database.fetch_one(q, p, db_path=tmp_db)

            db_execute(
                "INSERT INTO vehicles (vehicle_id, vehicle_model, status) VALUES (?, ?, ?)",
                ("VH-OK", "Model-A", "Active"),
            )
            db_execute(
                "INSERT INTO vehicles (vehicle_id, vehicle_model, status) VALUES (?, ?, ?)",
                ("VH-HOT", "Model-B", "Active"),
            )
            db_execute(
                "INSERT INTO vehicles (vehicle_id, vehicle_model, status) VALUES (?, ?, ?)",
                ("VH-EMPTY", "Model-C", "Active"),
            )
            db_execute(
                "INSERT INTO vehicles (vehicle_id, vehicle_model, status) VALUES (?, ?, ?)",
                ("VH-OFF", "Model-D", "Inactive"),
            )
            db_execute(
                "INSERT INTO telemetry (vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours) "
                "VALUES (?, ?, ?, ?, ?)",
                ("VH-OK", 91.5, 97.0, 13.9, 600.0),
            )
            db_execute(
                "INSERT INTO telemetry (vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours) "
                "VALUES (?, ?, ?, ?, ?)",
                ("VH-HOT", 125.0, 42.0, 13.8, 1200.0),
            )

            with (
                mock.patch.object(health_calculator, "execute_query", side_effect=db_execute),
                mock.patch.object(health_calculator, "fetch_all", side_effect=db_all),
                mock.patch.object(health_calculator, "fetch_one", side_effect=db_one),
            ):
                results = health_calculator.evaluate_all_vehicles(save=True)
                self.assertEqual([r["vehicle_id"] for r in results], ["VH-EMPTY", "VH-HOT", "VH-OK"])

                by_id = {r["vehicle_id"]: r for r in results}
                self.assertEqual(by_id["VH-OK"]["status"], "Healthy")
                self.assertEqual(by_id["VH-HOT"]["status"], "Critical")
                self.assertEqual(by_id["VH-EMPTY"]["status"], "Unknown")

                # Only valid results (VH-OK and VH-HOT) should be saved into health_scores.
                saved_rows = db_all(
                    "SELECT vehicle_id, health_score, risk_level, recommendation FROM health_scores ORDER BY vehicle_id"
                )
                self.assertEqual(len(saved_rows), 2)
                self.assertEqual(saved_rows[0]["vehicle_id"], "VH-HOT")
                self.assertEqual(saved_rows[0]["risk_level"], "Critical")
                self.assertEqual(saved_rows[1]["vehicle_id"], "VH-OK")
                self.assertEqual(saved_rows[1]["risk_level"], "Healthy")

                # get_telemetry_history returns stored telemetry newest first.
                history = health_calculator.get_telemetry_history("VH-HOT", limit=5)
                self.assertEqual(len(history), 1)
                self.assertEqual(history[0]["engine_temperature"], 125.0)

                # Invalid result cannot be persisted.
                with self.assertRaises(ValueError):
                    health_calculator.save_health_score(by_id["VH-EMPTY"])

    def test_rejects_blank_vehicle_id_and_invalid_history_limit(self) -> None:
        with self.assertRaises(ValueError):
            health_calculator.get_latest_telemetry("   ")
        with self.assertRaises(ValueError):
            health_calculator.get_telemetry_history("VH-001", limit=0)
        with self.assertRaises(ValueError):
            health_calculator.get_telemetry_history("VH-001", limit=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
