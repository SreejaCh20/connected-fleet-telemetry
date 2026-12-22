"""Unit tests for alert_service.py.

Uses an isolated temporary SQLite database so existing fleet.db records are
never modified during test runs.
"""

import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import alert_service
import database
import health_calculator


class AlertServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_fleet.db")
        database.init_db(self.db_path)

        self.db_execute = lambda q, p=(): database.execute_query(q, p, db_path=self.db_path)
        self.db_all = lambda q, p=(): database.fetch_all(q, p, db_path=self.db_path)
        self.db_one = lambda q, p=(): database.fetch_one(q, p, db_path=self.db_path)

        # Seed active test vehicles.
        for vid, model in (
            ("VH-THERMAL", "Truck-T"),
            ("VH-BATTERY", "Truck-B"),
            ("VH-HEALTHY", "Truck-H"),
            ("VH-EMPTY", "Truck-E"),
        ):
            self.db_execute(
                "INSERT INTO vehicles (vehicle_id, vehicle_model, status) VALUES (?, ?, ?)",
                (vid, model, "Active"),
            )

        self.patches = [
            mock.patch.object(alert_service, "execute_query", side_effect=self.db_execute),
            mock.patch.object(alert_service, "fetch_all", side_effect=self.db_all),
            mock.patch.object(alert_service, "fetch_one", side_effect=self.db_one),
            mock.patch.object(health_calculator, "fetch_all", side_effect=self.db_all),
            mock.patch.object(health_calculator, "fetch_one", side_effect=self.db_one),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self) -> None:
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmpdir.cleanup()

    def _insert_telemetry(
        self,
        vehicle_id: str,
        temp: float,
        engine_health: float,
        voltage: float,
        usage_hours: float,
    ) -> None:
        self.db_execute(
            "INSERT INTO telemetry (vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours) "
            "VALUES (?, ?, ?, ?, ?)",
            (vehicle_id, temp, engine_health, voltage, usage_hours),
        )

    def test_generates_thermal_engine_and_battery_alerts_with_fields(self) -> None:
        self._insert_telemetry("VH-THERMAL", 127.0, 35.0, 13.8, 1200.0)
        self._insert_telemetry("VH-BATTERY", 91.0, 88.0, 12.1, 3500.0)  # also triggers high_usage (ignored)
        self._insert_telemetry("VH-HEALTHY", 91.0, 96.0, 13.9, 900.0)

        created = alert_service.process_all_vehicle_alerts()
        self.assertEqual(len(created), 3)

        by_key = {(a["vehicle_id"], a["alert_type"]): a for a in created}
        self.assertEqual(by_key[("VH-THERMAL", "thermal_fault")]["severity"], "Critical")
        self.assertEqual(by_key[("VH-THERMAL", "engine_condition")]["severity"], "Critical")
        self.assertEqual(by_key[("VH-BATTERY", "battery_fault")]["severity"], "Warning")
        self.assertNotIn(("VH-BATTERY", "high_usage"), by_key)

        for alert in created:
            self.assertEqual(alert["status"], "Open")
            self.assertTrue(alert["message"])
            self.assertTrue(alert["created_at"])

    def test_prevents_duplicate_open_alerts_for_same_vehicle_and_fault(self) -> None:
        self._insert_telemetry("VH-THERMAL", 126.0, 42.0, 13.8, 1200.0)

        first_run = alert_service.process_vehicle_alerts("VH-THERMAL")
        second_run = alert_service.process_vehicle_alerts("VH-THERMAL")

        self.assertEqual(len(first_run), 2)
        self.assertEqual(second_run, [])
        self.assertEqual(len(alert_service.get_alerts(vehicle_id="VH-THERMAL")), 2)

    def test_allows_new_alert_after_previous_alert_is_resolved(self) -> None:
        self._insert_telemetry("VH-BATTERY", 91.0, 85.0, 11.4, 1500.0)

        first = alert_service.process_vehicle_alerts("VH-BATTERY")
        self.assertEqual(len(first), 1)
        first_id = first[0]["id"]
        self.assertEqual(first[0]["severity"], "Critical")

        # Duplicate blocked while Open.
        self.assertEqual(alert_service.process_vehicle_alerts("VH-BATTERY"), [])

        # Resolve the alert and verify re-evaluation creates a fresh Open alert.
        self.assertTrue(alert_service.resolve_alert(first_id))
        self.assertFalse(alert_service.resolve_alert(first_id))  # already Resolved

        reopened = alert_service.process_vehicle_alerts("VH-BATTERY")
        self.assertEqual(len(reopened), 1)
        self.assertNotEqual(reopened[0]["id"], first_id)
        self.assertEqual(reopened[0]["status"], "Open")

        all_alerts = alert_service.get_alerts(vehicle_id="VH-BATTERY")
        self.assertEqual(len(all_alerts), 2)
        open_alerts = alert_service.get_alerts(vehicle_id="VH-BATTERY", status="Open")
        resolved_alerts = alert_service.get_alerts(vehicle_id="VH-BATTERY", status="Resolved")
        self.assertEqual(len(open_alerts), 1)
        self.assertEqual(len(resolved_alerts), 1)

    def test_resolve_vehicle_alerts_by_type_and_all(self) -> None:
        self._insert_telemetry("VH-THERMAL", 126.0, 40.0, 13.8, 1200.0)
        alert_service.process_vehicle_alerts("VH-THERMAL")

        count_one = alert_service.resolve_vehicle_alerts("VH-THERMAL", alert_type="thermal_fault")
        self.assertEqual(count_one, 1)
        self.assertIsNone(alert_service.get_open_alert("VH-THERMAL", "thermal_fault"))
        self.assertIsNotNone(alert_service.get_open_alert("VH-THERMAL", "engine_condition"))

        count_rest = alert_service.resolve_vehicle_alerts("VH-THERMAL")
        self.assertEqual(count_rest, 1)
        self.assertEqual(alert_service.get_alerts(vehicle_id="VH-THERMAL", status="Open"), [])

    def test_handles_missing_telemetry_and_database_errors_safely(self) -> None:
        # Vehicle with no telemetry produces no alerts and does not raise.
        self.assertEqual(alert_service.process_vehicle_alerts("VH-EMPTY"), [])
        self.assertEqual(alert_service.generate_alerts_for_result(None), [])
        self.assertEqual(
            alert_service.generate_alerts_for_result({"vehicle_id": "VH-EMPTY", "status": "Unknown", "faults": []}),
            [],
        )

        # Simulated SQLite error during evaluation is handled safely.
        with mock.patch.object(
            health_calculator,
            "evaluate_vehicle_health",
            side_effect=sqlite3.Error("database is locked"),
        ):
            self.assertEqual(alert_service.process_vehicle_alerts("VH-THERMAL"), [])

        # Simulated SQLite error during insert is handled safely.
        self._insert_telemetry("VH-THERMAL", 126.0, 42.0, 13.8, 1200.0)
        result = health_calculator.evaluate_vehicle_health("VH-THERMAL")
        with mock.patch.object(
            alert_service,
            "execute_query",
            side_effect=sqlite3.Error("disk I/O error"),
        ):
            self.assertEqual(alert_service.generate_alerts_for_result(result), [])

    def test_validates_inputs(self) -> None:
        with self.assertRaises(ValueError):
            alert_service.create_alert("   ", "thermal_fault", "Warning", "bad")
        with self.assertRaises(ValueError):
            alert_service.create_alert("VH-THERMAL", "unsupported_fault", "Warning", "bad")
        with self.assertRaises(ValueError):
            alert_service.resolve_alert(0)
        with self.assertRaises(ValueError):
            alert_service.resolve_alert(True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
