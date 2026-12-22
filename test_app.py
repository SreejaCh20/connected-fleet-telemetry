"""Flask API integration tests for app.py, health_calculator.py, and alert_service.py.

Uses an isolated temporary SQLite database so fleet.db is never modified.
"""

import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import alert_service
import app as app_module
import auth_service
import database
import health_calculator


def _extract_csrf(html: str) -> str:
    import re

    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if match:
        return match.group(1)
    meta = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    if meta:
        return meta.group(1)
    raise AssertionError("CSRF token not found in rendered HTML.")


class FlaskApiIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_fleet.db")
        database.init_db(self.db_path)

        self.db_execute = lambda q, p=(): database.execute_query(q, p, db_path=self.db_path)
        self.db_all = lambda q, p=(): database.fetch_all(q, p, db_path=self.db_path)
        self.db_one = lambda q, p=(): database.fetch_one(q, p, db_path=self.db_path)

        # Seed vehicles and telemetry.
        self.db_execute(
            "INSERT INTO vehicles (vehicle_id, vehicle_model, registration_number, status) VALUES (?, ?, ?, ?)",
            ("VH-OK", "Tata Prima", "TS01AA0001", "Active"),
        )
        self.db_execute(
            "INSERT INTO vehicles (vehicle_id, vehicle_model, registration_number, status) VALUES (?, ?, ?, ?)",
            ("VH-CRIT", "Tata Ultra", "TS01AA0002", "Active"),
        )
        self.db_execute(
            "INSERT INTO vehicles (vehicle_id, vehicle_model, registration_number, status) VALUES (?, ?, ?, ?)",
            ("VH-EMPTY", "Ashok Leyland", "TS01AA0003", "Active"),
        )

        self.db_execute(
            "INSERT INTO telemetry (vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours) "
            "VALUES (?, ?, ?, ?, ?)",
            ("VH-OK", 91.0, 96.5, 13.9, 800.0),
        )
        self.db_execute(
            "INSERT INTO telemetry (vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours) "
            "VALUES (?, ?, ?, ?, ?)",
            ("VH-CRIT", 120.0, 48.0, 13.8, 1100.0),
        )
        self.db_execute(
            "INSERT INTO telemetry (vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours) "
            "VALUES (?, ?, ?, ?, ?)",
            ("VH-CRIT", 127.0, 35.0, 13.85, 1101.0),
        )

        self.patches = [
            mock.patch.object(app_module, "execute_query", side_effect=self.db_execute),
            mock.patch.object(app_module, "fetch_all", side_effect=self.db_all),
            mock.patch.object(app_module, "fetch_one", side_effect=self.db_one),
            mock.patch.object(health_calculator, "execute_query", side_effect=self.db_execute),
            mock.patch.object(health_calculator, "fetch_all", side_effect=self.db_all),
            mock.patch.object(health_calculator, "fetch_one", side_effect=self.db_one),
            mock.patch.object(alert_service, "execute_query", side_effect=self.db_execute),
            mock.patch.object(alert_service, "fetch_all", side_effect=self.db_all),
            mock.patch.object(alert_service, "fetch_one", side_effect=self.db_one),
            mock.patch.object(auth_service, "execute_query", side_effect=self.db_execute),
            mock.patch.object(auth_service, "fetch_all", side_effect=self.db_all),
            mock.patch.object(auth_service, "fetch_one", side_effect=self.db_one),
        ]
        for patcher in self.patches:
            patcher.start()

        self.manager = auth_service.create_user(
            full_name="Test Manager",
            email="manager@fleet.test",
            password="Password!123",
            role=auth_service.ROLE_FLEET_MANAGER,
            allow_elevated_roles=True,
        )
        self.client = app_module.app.test_client()
        login_page = self.client.get("/login")
        csrf = _extract_csrf(login_page.get_data(as_text=True))
        resp = self.client.post(
            "/login",
            data={
                "email": "manager@fleet.test",
                "password": "Password!123",
                "csrf_token": csrf,
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.csrf_token = _extract_csrf(resp.get_data(as_text=True))
        self.csrf_headers = {"X-CSRF-Token": self.csrf_token}

    def tearDown(self) -> None:
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmpdir.cleanup()

    def test_existing_vehicle_page_and_registration_routes_preserved(self) -> None:
        page = self.client.get("/vehicles")
        self.assertEqual(page.status_code, 200)

        listed = self.client.get("/api/vehicles")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.get_json()["count"], 3)

        created = self.client.post(
            "/api/vehicles",
            headers=self.csrf_headers,
            json={
                "vehicle_id": "VH-NEW",
                "vehicle_model": "Eicher Pro",
                "registration_number": "KA01AB9999",
            },
        )
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.get_json()["vehicle"]["vehicle_id"], "VH-NEW")

        fetched = self.client.get("/api/vehicles/VH-NEW")
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.get_json()["vehicle"]["vehicle_model"], "Eicher Pro")

    def test_get_all_and_single_vehicle_health(self) -> None:
        all_resp = self.client.get("/api/health")
        self.assertEqual(all_resp.status_code, 200)
        payload = all_resp.get_json()
        self.assertEqual(payload["count"], 3)
        by_id = {item["vehicle_id"]: item for item in payload["vehicles"]}
        self.assertEqual(by_id["VH-OK"]["status"], "Healthy")
        self.assertEqual(by_id["VH-CRIT"]["status"], "Critical")
        self.assertEqual(by_id["VH-EMPTY"]["status"], "Unknown")

        one_resp = self.client.get("/api/vehicles/VH-CRIT/health")
        self.assertEqual(one_resp.status_code, 200)
        health = one_resp.get_json()["health"]
        self.assertEqual(health["vehicle_id"], "VH-CRIT")
        self.assertEqual(health["vehicle_model"], "Tata Ultra")
        self.assertEqual(health["status"], "Critical")
        self.assertEqual(len(health["faults"]), 2)

        missing_resp = self.client.get("/api/vehicles/NO-SUCH-VEHICLE/health")
        self.assertEqual(missing_resp.status_code, 404)

    def test_get_telemetry_history_and_limit_validation(self) -> None:
        resp = self.client.get("/api/vehicles/VH-CRIT/telemetry?limit=1")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["telemetry"][0]["engine_temperature"], 127.0)

        full_resp = self.client.get("/api/vehicles/VH-CRIT/telemetry")
        self.assertEqual(full_resp.status_code, 200)
        self.assertEqual(full_resp.get_json()["count"], 2)

        for bad_limit in ("abc", "0", "-5", "501"):
            bad_resp = self.client.get(f"/api/vehicles/VH-CRIT/telemetry?limit={bad_limit}")
            self.assertEqual(bad_resp.status_code, 400)

        missing_resp = self.client.get("/api/vehicles/NO-SUCH-VEHICLE/telemetry")
        self.assertEqual(missing_resp.status_code, 404)

    def test_evaluate_vehicle_saves_score_generates_alerts_and_updates_dashboard(self) -> None:
        # Default empty POST saves health score and creates alerts.
        eval_resp = self.client.post("/api/vehicles/VH-CRIT/evaluate", headers=self.csrf_headers)
        self.assertEqual(eval_resp.status_code, 200)
        body = eval_resp.get_json()
        self.assertIsNotNone(body["health_score_id"])
        self.assertEqual(body["alerts_created_count"], 2)
        self.assertEqual(body["health"]["status"], "Critical")

        # Calling evaluate again must not duplicate Open alerts.
        second_resp = self.client.post(
            "/api/vehicles/VH-CRIT/evaluate",
            headers=self.csrf_headers,
            json={"save_health_score": False, "generate_alerts": True},
        )
        self.assertEqual(second_resp.status_code, 200)
        self.assertIsNone(second_resp.get_json()["health_score_id"])
        self.assertEqual(second_resp.get_json()["alerts_created_count"], 0)

        # Alerts endpoint returns the 2 Open alerts and supports filtering.
        alerts_resp = self.client.get("/api/alerts")
        self.assertEqual(alerts_resp.status_code, 200)
        self.assertEqual(alerts_resp.get_json()["count"], 2)

        filtered = self.client.get("/api/alerts?vehicle_id=VH-CRIT&status=Open")
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(filtered.get_json()["count"], 2)

        empty_filter = self.client.get("/api/alerts?vehicle_id=")
        self.assertEqual(empty_filter.status_code, 400)

        # Dashboard reflects the saved Critical score.
        dash = self.client.get("/api/dashboard")
        self.assertEqual(dash.status_code, 200)
        self.assertEqual(dash.get_json()["critical_vehicles"], 1)

        # Vehicle without telemetry returns 422 without saving or alerting.
        no_data = self.client.post("/api/vehicles/VH-EMPTY/evaluate", headers=self.csrf_headers)
        self.assertEqual(no_data.status_code, 422)
        self.assertIsNone(no_data.get_json()["health_score_id"])

        # Missing vehicle returns 404; invalid flag type / malformed JSON return 400.
        self.assertEqual(self.client.post("/api/vehicles/MISSING/evaluate", headers=self.csrf_headers).status_code, 404)
        self.assertEqual(
            self.client.post(
                "/api/vehicles/VH-OK/evaluate",
                headers=self.csrf_headers,
                json={"save_health_score": "yes"},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/vehicles/VH-OK/evaluate",
                headers=self.csrf_headers,
                data="{not-json",
                content_type="application/json",
            ).status_code,
            400,
        )

    def test_database_error_returns_500(self) -> None:
        with mock.patch.object(
            health_calculator,
            "evaluate_all_vehicles",
            side_effect=sqlite3.Error("database is locked"),
        ):
            resp = self.client.get("/api/health")
            self.assertEqual(resp.status_code, 500)
            self.assertEqual(resp.get_json()["error"], "Database error")

    def test_dashboard_and_alerts_pages_render(self) -> None:
        dashboard_page = self.client.get("/")
        self.assertEqual(dashboard_page.status_code, 200)
        dashboard_html = dashboard_page.get_data(as_text=True)
        self.assertIn("Fleet health dashboard", dashboard_html)
        self.assertIn("vehicle-health-grid", dashboard_html)
        self.assertIn("/static/css/style.css", dashboard_html)
        self.assertIn("/static/js/dashboard.js", dashboard_html)
        self.assertIn('href="/alerts"', dashboard_html)

        alerts_page = self.client.get("/alerts")
        self.assertEqual(alerts_page.status_code, 200)
        alerts_html = alerts_page.get_data(as_text=True)
        self.assertIn("Maintenance alerts", alerts_html)
        self.assertIn("filter-status", alerts_html)
        self.assertIn("filter-vehicle", alerts_html)
        self.assertIn("/static/js/alerts.js", alerts_html)

        vehicles_page = self.client.get("/vehicles")
        self.assertEqual(vehicles_page.status_code, 200)
        vehicles_html = vehicles_page.get_data(as_text=True)
        self.assertIn("vehicle-form", vehicles_html)
        self.assertIn('href="/alerts"', vehicles_html)

    def test_resolve_alert_endpoint_and_filters(self) -> None:
        # Generate 2 Open alerts via evaluate endpoint.
        eval_resp = self.client.post("/api/vehicles/VH-CRIT/evaluate", headers=self.csrf_headers)
        self.assertEqual(eval_resp.status_code, 200)
        created_alerts = eval_resp.get_json()["alerts_created"]
        self.assertEqual(len(created_alerts), 2)
        target_id = created_alerts[0]["id"]

        # Resolve one alert -> 200, status becomes Resolved.
        resolve_resp = self.client.post(
            f"/api/alerts/{target_id}/resolve",
            headers=self.csrf_headers,
        )
        self.assertEqual(resolve_resp.status_code, 200)
        resolved_alert = resolve_resp.get_json()["alert"]
        self.assertEqual(resolved_alert["id"], target_id)
        self.assertEqual(resolved_alert["status"], "Resolved")

        # Re-resolving returns 409 Conflict.
        duplicate_resolve = self.client.post(
            f"/api/alerts/{target_id}/resolve",
            headers=self.csrf_headers,
        )
        self.assertEqual(duplicate_resolve.status_code, 409)

        # Missing alert returns 404.
        missing_resolve = self.client.post("/api/alerts/99999/resolve", headers=self.csrf_headers)
        self.assertEqual(missing_resolve.status_code, 404)

        # Filtering reflects the updated status.
        open_resp = self.client.get("/api/alerts?status=Open")
        resolved_resp = self.client.get("/api/alerts?status=Resolved")
        self.assertEqual(open_resp.get_json()["count"], 1)
        self.assertEqual(resolved_resp.get_json()["count"], 1)

        # Simulated DB error returns 500.
        with mock.patch.object(
            alert_service,
            "resolve_alert",
            side_effect=sqlite3.Error("database is locked"),
        ):
            remaining_id = created_alerts[1]["id"]
            err_resp = self.client.post(
                f"/api/alerts/{remaining_id}/resolve",
                headers=self.csrf_headers,
            )
            self.assertEqual(err_resp.status_code, 500)
            self.assertEqual(err_resp.get_json()["error"], "Database error")

    def test_telemetry_trends_live_stale_and_empty_status(self) -> None:
        # 1. Empty telemetry table -> inactive, no crash, existing fields preserved.
        self.db_execute("DELETE FROM telemetry")
        empty_resp = self.client.get("/api/telemetry/trends?limit=10")
        self.assertEqual(empty_resp.status_code, 200)
        empty_data = empty_resp.get_json()
        self.assertEqual(empty_data["mode"], "fleet")
        self.assertIsNone(empty_data["vehicle_id"])
        self.assertEqual(empty_data["count"], 0)
        self.assertEqual(empty_data["points"], [])
        self.assertIn("alert_distribution", empty_data)
        self.assertFalse(empty_data["simulator_thread_running"])
        self.assertFalse(empty_data["telemetry_live"])
        self.assertEqual(empty_data["telemetry_status"], "inactive")
        self.assertIsNone(empty_data["latest_recorded_at"])

        # 2. Stale telemetry (>15s old) -> stale / not live.
        self.db_execute(
            "INSERT INTO vehicles (vehicle_id, vehicle_model, registration_number, status) VALUES (?, ?, ?, ?)",
            ("VH-TREND", "Trend Truck", "TR01AA0001", "Active"),
        )
        self.db_execute(
            "INSERT INTO telemetry (vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours, recorded_at) "
            "VALUES (?, ?, ?, ?, ?, datetime('now', '-120 seconds'))",
            ("VH-TREND", 92.0, 90.0, 13.8, 120.5),
        )
        stale_resp = self.client.get("/api/telemetry/trends?limit=10&vehicle_id=VH-TREND")
        self.assertEqual(stale_resp.status_code, 200)
        stale_data = stale_resp.get_json()
        self.assertEqual(stale_data["mode"], "vehicle")
        self.assertEqual(stale_data["vehicle_id"], "VH-TREND")
        self.assertEqual(stale_data["count"], 1)
        self.assertFalse(stale_data["simulator_thread_running"])
        self.assertFalse(stale_data["telemetry_live"])
        self.assertEqual(stale_data["telemetry_status"], "stale")
        self.assertGreater(stale_data["age_seconds"], 15)

        # 3. Fresh telemetry (<=15s old) -> live.
        self.db_execute(
            "INSERT INTO telemetry (vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours, recorded_at) "
            "VALUES (?, ?, ?, ?, ?, datetime('now', '-2 seconds'))",
            ("VH-TREND", 94.5, 89.2, 13.7, 120.6),
        )
        live_resp = self.client.get("/api/telemetry/trends?limit=10&vehicle_id=VH-TREND")
        self.assertEqual(live_resp.status_code, 200)
        live_data = live_resp.get_json()
        self.assertEqual(live_data["count"], 2)
        self.assertTrue(live_data["simulator_thread_running"])
        self.assertTrue(live_data["telemetry_live"])
        self.assertEqual(live_data["telemetry_status"], "live")
        self.assertLessEqual(live_data["age_seconds"], 15)


if __name__ == "__main__":
    unittest.main(verbosity=2)
