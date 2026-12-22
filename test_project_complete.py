"""Integration tests for multi-vehicle management, reports, simulation, and app_aws.py.

Uses an isolated temporary SQLite database and mocked AWS clients so fleet.db
is never polluted and no real AWS account or credentials are required.
"""

import os
import re
import tempfile
import unittest
from unittest import mock

import alert_service
import app as app_module
import app_aws
import auth_service
import database
import health_calculator
import simulator


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if match:
        return match.group(1)
    meta = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    if meta:
        return meta.group(1)
    raise AssertionError("CSRF token not found in HTML response.")


class CompleteProjectTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_fleet.db")
        database.init_db(self.db_path)

        self.db_execute = lambda q, p=(): database.execute_query(q, p, db_path=self.db_path)
        self.db_all = lambda q, p=(): database.fetch_all(q, p, db_path=self.db_path)
        self.db_one = lambda q, p=(): database.fetch_one(q, p, db_path=self.db_path)

        self.patches = [
            mock.patch.object(app_module, "execute_query", side_effect=self.db_execute),
            mock.patch.object(app_module, "fetch_all", side_effect=self.db_all),
            mock.patch.object(app_module, "fetch_one", side_effect=self.db_one),
            mock.patch.object(auth_service, "execute_query", side_effect=self.db_execute),
            mock.patch.object(auth_service, "fetch_all", side_effect=self.db_all),
            mock.patch.object(auth_service, "fetch_one", side_effect=self.db_one),
            mock.patch.object(health_calculator, "execute_query", side_effect=self.db_execute),
            mock.patch.object(health_calculator, "fetch_all", side_effect=self.db_all),
            mock.patch.object(health_calculator, "fetch_one", side_effect=self.db_one),
            mock.patch.object(alert_service, "execute_query", side_effect=self.db_execute),
            mock.patch.object(alert_service, "fetch_all", side_effect=self.db_all),
            mock.patch.object(alert_service, "fetch_one", side_effect=self.db_one),
            mock.patch.object(simulator, "execute_query", side_effect=self.db_execute),
            mock.patch.object(simulator, "fetch_all", side_effect=self.db_all),
            mock.patch.object(simulator, "fetch_one", side_effect=self.db_one),
        ]
        for patcher in self.patches:
            patcher.start()

        self.admin = auth_service.create_user(
            full_name="Fleet Admin",
            email="admin@complete.test",
            password="Admin!Password1",
            role=auth_service.ROLE_ADMIN,
            allow_admin=True,
        )
        self.manager = auth_service.create_user(
            full_name="Fleet Mgr",
            email="mgr@complete.test",
            password="Manager!Password1",
            role=auth_service.ROLE_FLEET_MANAGER,
            allow_elevated_roles=True,
        )

        self.admin_client = app_module.app.test_client()
        self.admin_csrf = self._login(self.admin_client, "admin@complete.test", "Admin!Password1")

        self.mgr_client = app_module.app.test_client()
        self.mgr_csrf = self._login(self.mgr_client, "mgr@complete.test", "Manager!Password1")

    def tearDown(self) -> None:
        simulator.stop_background_simulation()
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmpdir.cleanup()

    def _login(self, client, email: str, password: str) -> str:
        login_html = client.get("/login").get_data(as_text=True)
        csrf = _extract_csrf(login_html)
        resp = client.post(
            "/login",
            data={"email": email, "password": password, "csrf_token": csrf},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        return _extract_csrf(resp.get_data(as_text=True))

    def test_five_plus_vehicles_independent_telemetry_health_alerts_and_reports(self) -> None:
        headers = {"X-CSRF-Token": self.admin_csrf}
        vehicles = [
            ("FLT-101", "Tata Prima", "Tata Motors", "TS09AA1001", "Heavy Truck", "Diesel", 2023, "Active"),
            ("FLT-102", "Ashok Leyland 2820", "Ashok Leyland", "TS09AA1002", "Heavy Truck", "Diesel", 2022, "Active"),
            ("FLT-103", "Eicher Pro 3015", "Eicher", "TS09AA1003", "Light Truck", "CNG", 2024, "Active"),
            ("FLT-104", "Mahindra Treo", "Mahindra", "TS09AA1004", "Delivery Van", "Electric", 2024, "Active"),
            ("FLT-105", "Volvo 9400", "Volvo", "TS09AA1005", "Bus", "Diesel", 2021, "Active"),
            ("FLT-OFF", "Reserve Van", "Force", "TS09AA1099", "Delivery Van", "Diesel", 2020, "Inactive"),
        ]

        for vid, model, mfg, reg, vtype, fuel, year, status in vehicles:
            resp = self.admin_client.post(
                "/api/vehicles",
                headers=headers,
                json={
                    "vehicle_id": vid,
                    "vehicle_model": model,
                    "manufacturer": mfg,
                    "registration_number": reg,
                    "vehicle_type": vtype,
                    "fuel_type": fuel,
                    "manufacturing_year": year,
                    "status": status,
                    "description": f"Unit {vid}",
                },
            )
            self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))

        # Duplicate vehicle ID and duplicate registration number rejected (409).
        self.assertEqual(
            self.admin_client.post(
                "/api/vehicles",
                headers=headers,
                json={"vehicle_id": "FLT-101", "vehicle_model": "Dup", "registration_number": "TS09XX9999"},
            ).status_code,
            409,
        )
        self.assertEqual(
            self.admin_client.post(
                "/api/vehicles",
                headers=headers,
                json={"vehicle_id": "FLT-999", "vehicle_model": "DupReg", "registration_number": "ts09aa1002"},
            ).status_code,
            409,
        )

        # Search and filter vehicles work.
        search_resp = self.admin_client.get("/api/vehicles?search=Volvo")
        self.assertEqual(search_resp.status_code, 200)
        self.assertEqual(search_resp.get_json()["count"], 1)

        active_resp = self.admin_client.get("/api/vehicles?status=Active")
        self.assertEqual(active_resp.get_json()["count"], 5)

        # Edit vehicle details works.
        edit_resp = self.admin_client.put(
            "/api/vehicles/FLT-101",
            headers=headers,
            json={"vehicle_model": "Tata Prima 5530.S", "description": "Updated depot"},
        )
        self.assertEqual(edit_resp.status_code, 200)
        self.assertEqual(edit_resp.get_json()["vehicle"]["vehicle_model"], "Tata Prima 5530.S")

        # Run single simulation cycle: generates telemetry ONLY for 5 active vehicles.
        run_resp = self.admin_client.post("/api/simulation/run-once", headers=headers)
        self.assertEqual(run_resp.status_code, 200)
        run_data = run_resp.get_json()
        self.assertEqual(run_data["stored_count"], 5)
        self.assertEqual(run_data["evaluated_count"], 5)

        # Inactive vehicle has zero telemetry rows.
        self.assertEqual(self.db_one("SELECT COUNT(*) AS c FROM telemetry WHERE vehicle_id = 'FLT-OFF'")["c"], 0)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS c FROM health_scores")["c"], 5)

        # Deactivating FLT-101 preserves its historical telemetry and health scores.
        deact = self.admin_client.post(
            "/api/vehicles/FLT-101/status",
            headers=headers,
            json={"status": "Inactive"},
        )
        self.assertEqual(deact.status_code, 200)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS c FROM telemetry WHERE vehicle_id = 'FLT-101'")["c"], 1)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS c FROM health_scores WHERE vehicle_id = 'FLT-101'")["c"], 1)

        # New pages render cleanly.
        for page_path in ("/", "/vehicles", "/vehicles/add", "/vehicles/FLT-101", "/alerts", "/reports", "/simulation"):
            resp = self.admin_client.get(page_path)
            self.assertEqual(resp.status_code, 200, f"Failed page {page_path}")

        # Reports API and CSV exports work.
        reports = self.admin_client.get("/api/reports")
        self.assertEqual(reports.status_code, 200)
        self.assertEqual(reports.get_json()["total_vehicles"], 6)

        csv_vehicles = self.admin_client.get("/api/reports/export/vehicles")
        self.assertEqual(csv_vehicles.status_code, 200)
        self.assertIn("text/csv", csv_vehicles.content_type)
        self.assertIn("FLT-101", csv_vehicles.get_data(as_text=True))

        csv_alerts = self.admin_client.get("/api/reports/export/alerts")
        self.assertEqual(csv_alerts.status_code, 200)
        self.assertIn("text/csv", csv_alerts.content_type)

        # Fleet Manager has full Simulation Management access (200), matching Admin.
        mgr_headers = {"X-CSRF-Token": self.mgr_csrf}
        self.assertEqual(self.mgr_client.get("/simulation").status_code, 200)
        sim_status_resp = self.mgr_client.get("/api/simulation/status")
        self.assertEqual(sim_status_resp.status_code, 200)
        sim_status_data = sim_status_resp.get_json()
        for key in (
            "running",
            "interval_seconds",
            "started_at",
            "active_vehicle_count",
            "cycles_completed",
            "last_stored_count",
            "latest_readings",
        ):
            self.assertIn(key, sim_status_data)

        first_start = self.mgr_client.post("/api/simulation/start", headers=mgr_headers, json={"interval_seconds": 10})
        self.assertEqual(first_start.status_code, 200)
        self.assertTrue(first_start.get_json()["started"])
        self.assertTrue(first_start.get_json()["running"])

        dup_start = self.mgr_client.post("/api/simulation/start", headers=mgr_headers, json={"interval_seconds": 5})
        self.assertEqual(dup_start.status_code, 200)
        self.assertFalse(dup_start.get_json()["started"])
        self.assertTrue(dup_start.get_json()["running"])

        stop_resp = self.mgr_client.post("/api/simulation/stop", headers=mgr_headers)
        self.assertEqual(stop_resp.status_code, 200)
        self.assertTrue(stop_resp.get_json()["stopped"])
        self.assertFalse(stop_resp.get_json()["running"])

        self.assertEqual(self.mgr_client.post("/api/simulation/run-once", headers=mgr_headers).status_code, 200)

    def test_alerts_include_vehicle_model_and_support_severity_search(self) -> None:
        self.db_execute(
            "INSERT INTO vehicles (vehicle_id, vehicle_model, registration_number, status) VALUES (?, ?, ?, ?)",
            ("ALR-1", "Eicher Heavy", "MH12AB1234", "Active"),
        )
        self.db_execute(
            "INSERT INTO telemetry (vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours) "
            "VALUES (?, ?, ?, ?, ?)",
            ("ALR-1", 128.0, 40.0, 13.8, 1200.0),
        )
        created = alert_service.process_vehicle_alerts("ALR-1")
        self.assertEqual(len(created), 2)
        self.assertEqual(created[0]["vehicle_model"], "Eicher Heavy")

        resp = self.admin_client.get("/api/alerts?severity=Critical&search=Eicher")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["count"], 2)

    def test_aws_module_local_mode_and_mocked_services(self) -> None:
        # Local mode requires no credentials and safely skips publishing.
        with mock.patch.dict(os.environ, {"AWS_MODE": "local", "AWS_SNS_TOPIC_ARN": "", "AWS_IOT_ENDPOINT": ""}, clear=False):
            cfg = app_aws.get_aws_config()
            self.assertEqual(cfg["mode"], "local")
            self.assertFalse(app_aws.is_aws_mode_enabled())
            self.assertFalse(app_aws.send_critical_alert_notification({"severity": "Critical"})["sent"])
            self.assertFalse(app_aws.publish_telemetry_to_iot({"vehicle_id": "CF-1001"})["published"])
            self.assertFalse(app_aws.publish_fleet_metrics({})["published"])

        # Dry-run table definitions list all 4 expected DynamoDB tables.
        dry = app_aws.create_dynamodb_tables(dry_run=True)
        self.assertEqual(
            dry["tables"],
            ["FleetVehicles", "VehicleTelemetry", "VehicleHealth", "VehicleAlerts"],
        )

        # Mocked DynamoDB / SNS / IoT Core / CloudWatch calls.
        fake_table = mock.MagicMock()
        fake_ddb = mock.MagicMock()
        fake_ddb.Table.return_value = fake_table
        fake_sns = mock.MagicMock()
        fake_sns.publish.return_value = {"MessageId": "msg-123"}
        fake_iot = mock.MagicMock()
        fake_cw = mock.MagicMock()

        env_vars = {
            "AWS_MODE": "aws",
            "AWS_REGION": "us-east-1",
            "AWS_SNS_TOPIC_ARN": "arn:aws:sns:us-east-1:123456789012:fleet-alerts",
            "AWS_IOT_ENDPOINT": "example-ats.iot.us-east-1.amazonaws.com",
        }
        with (
            mock.patch.dict(os.environ, env_vars, clear=False),
            mock.patch.object(app_aws, "_dynamodb_resource", return_value=fake_ddb),
            mock.patch.object(app_aws, "_sns_client", return_value=fake_sns),
            mock.patch.object(app_aws, "_iot_data_client", return_value=fake_iot),
            mock.patch.object(app_aws, "_cloudwatch_client", return_value=fake_cw),
        ):
            self.assertTrue(app_aws.put_vehicle({"vehicle_id": "V1", "vehicle_model": "Truck"})["ok"])
            self.assertTrue(app_aws.put_telemetry({"vehicle_id": "V1", "engine_temperature": 95.5, "engine_health": 90.0, "battery_voltage": 13.8, "usage_hours": 500.2})["ok"])
            self.assertTrue(app_aws.put_health_result({"vehicle_id": "V1", "health_score": 88.5, "status": "Healthy", "faults": []})["ok"])
            self.assertTrue(app_aws.put_alert({"id": 1, "vehicle_id": "V1", "alert_type": "thermal_fault", "severity": "Critical", "message": "Overheating"})["ok"])
            self.assertTrue(app_aws.send_critical_alert_notification({"vehicle_id": "V1", "alert_type": "thermal_fault", "severity": "Critical", "message": "Overheating"})["sent"])
            self.assertFalse(app_aws.send_critical_alert_notification({"vehicle_id": "V1", "alert_type": "thermal_fault", "severity": "Warning", "message": "Warm"})["sent"])
            iot_res = app_aws.publish_telemetry_to_iot({"vehicle_id": "V1", "engine_temperature": 95.5})
            self.assertTrue(iot_res["published"])
            self.assertEqual(iot_res["topic"], "fleet/vehicles/V1/telemetry")
            self.assertTrue(app_aws.publish_fleet_metrics({"active_vehicles": 5, "critical_vehicles": 1})["published"])

        # Lambda-ready handlers work directly with event dicts.
        lambda_res = app_aws.lambda_process_alerts(
            {
                "vehicle_id": "LAM-1",
                "telemetry": {
                    "engine_temperature": 125.0,
                    "engine_health": 45.0,
                    "battery_voltage": 13.9,
                    "usage_hours": 800.0,
                },
            }
        )
        self.assertEqual(lambda_res["statusCode"], 200)
        self.assertEqual(lambda_res["body"]["status"], "Critical")
        self.assertGreaterEqual(lambda_res["body"]["fault_count"], 1)

    def test_seed_demo_vehicles_is_idempotent_and_live_fields_present(self) -> None:
        first = database.seed_demo_vehicles(self.db_path)
        self.assertEqual(first["inserted"], 12)
        self.assertEqual(first["skipped"], 0)

        second = database.seed_demo_vehicles(self.db_path)
        self.assertEqual(second["inserted"], 0)
        self.assertEqual(second["skipped"], 12)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS c FROM vehicles")["c"], 12)

        # Dashboard and health endpoints expose latest_telemetry_id/at for LIVE detection.
        dash = self.admin_client.get("/api/dashboard").get_json()
        health = self.admin_client.get("/api/health").get_json()
        self.assertIn("latest_telemetry_id", dash)
        self.assertIn("latest_telemetry_at", dash)
        self.assertIn("latest_telemetry_id", health)
        self.assertIn("latest_telemetry_at", health)


if __name__ == "__main__":
    unittest.main(verbosity=2)
