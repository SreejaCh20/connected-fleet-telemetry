"""Authentication, CSRF, Driver isolation, and 3-role RBAC tests."""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from unittest import mock

import alert_service
import app as app_module
import auth_service
import database
import health_calculator


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if match:
        return match.group(1)
    meta = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    if meta:
        return meta.group(1)
    raise AssertionError("CSRF token not found in HTML response.")


class AuthAndRbacTests(unittest.TestCase):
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
        ]
        for patcher in self.patches:
            patcher.start()

        # Seed two vehicles with distinct telemetry and alerts.
        self.db_execute(
            "INSERT INTO vehicles (vehicle_id, vehicle_model, registration_number, status) VALUES (?, ?, ?, ?)",
            ("CF-1001", "Tata Ultra T.16", "TS09AA1001", "Active"),
        )
        self.db_execute(
            "INSERT INTO vehicles (vehicle_id, vehicle_model, registration_number, status) VALUES (?, ?, ?, ?)",
            ("CF-1002", "Tata Prima 2825", "TS09AA1002", "Active"),
        )
        self.db_execute(
            "INSERT INTO telemetry (vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours) "
            "VALUES (?, ?, ?, ?, ?)",
            ("CF-1001", 126.0, 42.0, 13.8, 1100.0),
        )
        self.db_execute(
            "INSERT INTO telemetry (vehicle_id, engine_temperature, engine_health, battery_voltage, usage_hours) "
            "VALUES (?, ?, ?, ?, ?)",
            ("CF-1002", 91.0, 96.0, 13.9, 500.0),
        )
        alert_service.process_vehicle_alerts("CF-1001")

        self.admin = auth_service.create_user(
            full_name="Site Admin",
            email="admin@fleet.test",
            password="Admin!Password1",
            role=auth_service.ROLE_ADMIN,
            allow_admin=True,
        )
        self.client = app_module.app.test_client()

    def tearDown(self) -> None:
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmpdir.cleanup()

    def _signup(self, name: str, email: str, password: str, confirm: str | None = None, role: str = "driver"):
        page = self.client.get("/signup")
        csrf = _extract_csrf(page.get_data(as_text=True))
        return self.client.post(
            "/signup",
            data={
                "full_name": name,
                "email": email,
                "password": password,
                "confirm_password": password if confirm is None else confirm,
                "role": role,
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )

    def _login(self, email: str, password: str, client=None):
        c = client or self.client
        page = c.get("/login")
        csrf = _extract_csrf(page.get_data(as_text=True))
        return c.post(
            "/login",
            data={"email": email, "password": password, "csrf_token": csrf, "remember_me": "1"},
            follow_redirects=False,
        ), csrf

    def test_login_and_signup_pages_render_split_screen_assets(self) -> None:
        login_html = self.client.get("/login").get_data(as_text=True)
        self.assertNotIn("fleet-highway.mp4", login_html)
        self.assertNotIn("fleet-hero.jpg", login_html)
        self.assertIn("auth-static-body", login_html)
        self.assertIn("data-toggle-password", login_html)
        self.assertIn("Welcome back", login_html)
        self.assertIn("Remember me", login_html)
        self.assertIn("Back to Home", login_html)
        self.assertIn('href="/"', login_html)
        self.assertNotIn("cinema-branding", login_html)
        self.assertNotIn("Smart Fleet Monitoring", login_html)

        signup_html = self.client.get("/signup").get_data(as_text=True)
        self.assertNotIn("fleet-highway.mp4", signup_html)
        self.assertNotIn("fleet-hero.jpg", signup_html)
        self.assertIn("auth-static-body", signup_html)
        self.assertIn("Create Driver account", signup_html)
        self.assertIn("Back to Home", signup_html)
        self.assertIn('href="/"', signup_html)
        self.assertIn('href="/login"', signup_html)
        self.assertNotIn("cinema-branding", signup_html)
        self.assertNotIn("Smart Fleet Monitoring", signup_html)
        self.assertNotIn('value="admin"', signup_html)
        self.assertNotIn('value="fleet_manager"', signup_html)

    def test_public_signup_always_creates_driver_and_blocks_elevated_roles(self) -> None:
        resp = self._signup("Priya Driver", "Priya@Fleet.Test", "Strong!Pass9")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login?registered=1", resp.headers["Location"])

        stored = self.db_one(
            "SELECT email, password_hash, role, assigned_vehicle_id, is_active FROM users WHERE LOWER(email) = ?",
            ("priya@fleet.test",),
        )
        self.assertIsNotNone(stored)
        self.assertNotEqual(stored["password_hash"], "Strong!Pass9")
        self.assertEqual(stored["role"], "driver")
        self.assertIsNone(stored["assigned_vehicle_id"])

        # Duplicate email rejected (409).
        self.assertEqual(self._signup("Dup", "priya@fleet.test", "Strong!Pass9").status_code, 409)

        # Public signup blocks admin and fleet_manager (403).
        for forbidden_role in ("admin", "fleet_manager"):
            attempt_email = f"blocked-{forbidden_role}@fleet.test"
            attempt = self._signup("Blocked", attempt_email, "Strong!Pass9", role=forbidden_role)
            self.assertEqual(attempt.status_code, 403)
            self.assertIsNone(self.db_one("SELECT id FROM users WHERE email = ?", (attempt_email,)))

    def test_unassigned_driver_sees_clear_message_and_no_other_vehicle(self) -> None:
        self._signup("New Driver", "newdrv@fleet.test", "Valid!Pass1")
        login_resp, _ = self._login("newdrv@fleet.test", "Valid!Pass1")
        self.assertEqual(login_resp.status_code, 302)
        self.assertEqual(login_resp.headers["Location"], "/driver")

        my_v = self.client.get("/api/driver/my-vehicle").get_json()
        self.assertFalse(my_v["assigned"])
        self.assertEqual(
            my_v["message"],
            "Your vehicle has not been assigned yet. Please contact your administrator.",
        )

        # Cannot access any vehicle or fleet endpoint.
        self.assertEqual(self.client.get("/vehicles/CF-1001").status_code, 403)
        self.assertEqual(self.client.get("/api/vehicles/CF-1001/telemetry").status_code, 403)
        self.assertEqual(self.client.get("/api/vehicles/CF-1001/health").status_code, 403)
        self.assertEqual(self.client.get("/api/telemetry/trends").status_code, 403)
        self.assertEqual(self.client.get("/api/alerts").get_json()["count"], 0)

    def test_driver_strictly_isolated_to_assigned_vehicle(self) -> None:
        # Admin creates Driver 1 (CF-1001) and Driver 2 (CF-1002).
        drv1 = auth_service.create_user(
            full_name="Driver One",
            email="drv1@fleet.test",
            password="Valid!Pass1",
            role=auth_service.ROLE_DRIVER,
            assigned_vehicle_id="CF-1001",
        )
        drv2 = auth_service.create_user(
            full_name="Driver Two",
            email="drv2@fleet.test",
            password="Valid!Pass2",
            role=auth_service.ROLE_DRIVER,
            assigned_vehicle_id="CF-1002",
        )
        self.assertEqual(drv1["assigned_vehicle_id"], "CF-1001")
        self.assertEqual(drv2["assigned_vehicle_id"], "CF-1002")

        # Duplicate active vehicle assignment rejected.
        with self.assertRaises(auth_service.VehicleAssignmentError):
            auth_service.assign_vehicle_to_driver(drv2["id"], "CF-1001")

        # Log in as Driver 1 -> dedicated /driver dashboard.
        login_resp, pre_csrf = self._login("drv1@fleet.test", "Valid!Pass1")
        self.assertEqual(login_resp.status_code, 302)
        self.assertEqual(login_resp.headers["Location"], "/driver")

        drv_html = self.client.get("/driver").get_data(as_text=True)
        post_csrf = _extract_csrf(drv_html)
        self.assertNotEqual(pre_csrf, post_csrf)
        self.assertIn("Driver One", drv_html)
        self.assertIn("My Alerts", drv_html)
        self.assertNotIn("/admin/users", drv_html)
        self.assertNotIn("/simulation", drv_html)
        self.assertNotIn("/reports", drv_html)
        headers = {"X-CSRF-Token": post_csrf}

        # Allowed: ONLY own vehicle CF-1001.
        my_data = self.client.get("/api/driver/my-vehicle").get_json()
        self.assertTrue(my_data["assigned"])
        self.assertEqual(my_data["vehicle"]["vehicle_id"], "CF-1001")
        self.assertEqual(my_data["health"]["telemetry"]["engine_temperature"], 126.0)
        self.assertEqual(self.client.get("/vehicles/CF-1001").status_code, 200)
        self.assertEqual(self.client.get("/api/vehicles/CF-1001/telemetry").status_code, 200)
        self.assertEqual(self.client.get("/api/vehicles/CF-1001/health").status_code, 200)
        self.assertEqual(self.client.get("/api/alerts").get_json()["count"], 2)

        # Blocked (403): Other vehicle CF-1002 through every URL/API!
        self.assertEqual(self.client.get("/vehicles/CF-1002").status_code, 403)
        self.assertEqual(self.client.get("/api/vehicles/CF-1002").status_code, 403)
        self.assertEqual(self.client.get("/api/vehicles/CF-1002/telemetry").status_code, 403)
        self.assertEqual(self.client.get("/api/vehicles/CF-1002/health").status_code, 403)
        self.assertEqual(self.client.get("/api/telemetry/trends?vehicle_id=CF-1002").status_code, 403)
        self.assertEqual(self.client.get("/api/alerts?vehicle_id=CF-1002").status_code, 403)

        # Blocked (403): Fleet-wide pages, stats, mutations, reports, sim, admin.
        for path in ("/vehicles", "/vehicles/add", "/reports", "/simulation", "/admin/users"):
            self.assertEqual(self.client.get(path).status_code, 403)
        for api in ("/api/dashboard", "/api/health", "/api/vehicles", "/api/reports", "/api/reports/export/vehicles", "/api/simulation/status", "/api/admin/users"):
            self.assertEqual(self.client.get(api).status_code, 403)

        alert_id = my_data["alerts"][0]["id"]
        self.assertEqual(self.client.post(f"/api/alerts/{alert_id}/resolve", headers=headers).status_code, 403)
        self.assertEqual(self.client.post("/api/vehicles", headers=headers, json={"vehicle_id": "V-NO", "vehicle_model": "No"}).status_code, 403)
        self.assertEqual(self.client.put("/api/vehicles/CF-1001", headers=headers, json={"vehicle_model": "Hack"}).status_code, 403)
        self.assertEqual(self.client.post("/api/vehicles/CF-1001/status", headers=headers, json={"status": "Inactive"}).status_code, 403)
        self.assertEqual(self.client.post("/api/simulation/start", headers=headers).status_code, 403)
        self.assertEqual(self.client.post("/api/simulation/stop", headers=headers).status_code, 403)
        self.assertEqual(self.client.post("/api/simulation/run-once", headers=headers).status_code, 403)

    def test_admin_assigns_reassigns_unassigns_and_changes_roles(self) -> None:
        self._signup("Driver X", "drvx@fleet.test", "Valid!Pass1")
        drvx_id = self.db_one("SELECT id FROM users WHERE email = ?", ("drvx@fleet.test",))["id"]

        login_resp, _ = self._login("admin@fleet.test", "Admin!Password1")
        self.assertEqual(login_resp.status_code, 302)
        self.assertEqual(login_resp.headers["Location"], "/")
        # Dashboard renders on login and stays on Dashboard when refreshed.
        dash_resp = self.client.get("/")
        self.assertEqual(dash_resp.status_code, 200)
        self.assertIn('href="/admin/users"', dash_resp.get_data(as_text=True))
        self.assertEqual(self.client.get("/").status_code, 200)
        # User Management remains accessible from its sidebar link.
        csrf = _extract_csrf(self.client.get("/admin/users").get_data(as_text=True))
        headers = {"X-CSRF-Token": csrf}

        # Assign CF-1001 to Driver X.
        a1 = self.client.post(
            f"/api/admin/users/{drvx_id}/assign-vehicle",
            headers=headers,
            json={"vehicle_id": "CF-1001"},
        )
        self.assertEqual(a1.status_code, 200)
        self.assertEqual(a1.get_json()["user"]["assigned_vehicle_id"], "CF-1001")
        self.assertEqual(a1.get_json()["user"]["assigned_vehicle_model"], "Tata Ultra T.16")

        # Reassign CF-1001 -> CF-1002.
        a2 = self.client.post(
            f"/api/admin/users/{drvx_id}/assign-vehicle",
            headers=headers,
            json={"vehicle_id": "CF-1002"},
        )
        self.assertEqual(a2.status_code, 200)
        self.assertEqual(a2.get_json()["user"]["assigned_vehicle_id"], "CF-1002")

        # Unassign vehicle.
        a3 = self.client.post(
            f"/api/admin/users/{drvx_id}/assign-vehicle",
            headers=headers,
            json={"vehicle_id": None},
        )
        self.assertEqual(a3.status_code, 200)
        self.assertIsNone(a3.get_json()["user"]["assigned_vehicle_id"])

        # Promote Driver -> Fleet Manager; cannot promote to Admin.
        p1 = self.client.post(
            f"/api/admin/users/{drvx_id}/role",
            headers=headers,
            json={"role": "fleet_manager"},
        )
        self.assertEqual(p1.status_code, 200)
        self.assertEqual(p1.get_json()["user"]["role"], "fleet_manager")
        self.assertEqual(
            self.client.post(f"/api/admin/users/{drvx_id}/role", headers=headers, json={"role": "admin"}).status_code,
            403,
        )

        # Deactivating user invalidates active session immediately.
        mgr_client = app_module.app.test_client()
        self._login("drvx@fleet.test", "Valid!Pass1", client=mgr_client)
        self.assertEqual(mgr_client.get("/api/vehicles").status_code, 200)
        self.client.post(f"/api/admin/users/{drvx_id}/status", headers=headers, json={"is_active": False})
        self.assertEqual(mgr_client.get("/api/vehicles").status_code, 401)
        self.assertEqual(self._login("drvx@fleet.test", "Valid!Pass1", client=mgr_client)[0].status_code, 401)

    def test_fleet_manager_simulation_allowed_admin_blocked(self) -> None:
        auth_service.create_user(
            full_name="Manager One",
            email="mgr@fleet.test",
            password="Valid!Pass1",
            role=auth_service.ROLE_FLEET_MANAGER,
            allow_elevated_roles=True,
        )
        login_resp, _ = self._login("mgr@fleet.test", "Valid!Pass1")
        self.assertEqual(login_resp.status_code, 302)
        self.assertEqual(login_resp.headers["Location"], "/")

        for ok_path in ("/", "/vehicles", "/vehicles/add", "/alerts", "/reports", "/simulation"):
            self.assertEqual(self.client.get(ok_path).status_code, 200)

        sim_html = self.client.get("/simulation").get_data(as_text=True)
        post_csrf = _extract_csrf(sim_html)
        self.assertIn('href="/simulation"', sim_html)
        self.assertIn('id="sim-start-button"', sim_html)
        self.assertIn('id="sim-stop-button"', sim_html)
        self.assertIn('id="sim-once-button"', sim_html)
        self.assertIn('id="sim-interval-input"', sim_html)
        self.assertNotIn('href="/admin/users"', sim_html)

        headers = {"X-CSRF-Token": post_csrf}
        self.assertEqual(self.client.get("/api/simulation/status").status_code, 200)
        self.assertEqual(self.client.post("/api/simulation/start", headers=headers, json={"interval_seconds": 15}).status_code, 200)
        self.assertEqual(self.client.post("/api/simulation/stop", headers=headers).status_code, 200)
        self.assertEqual(self.client.post("/api/simulation/run-once", headers=headers).status_code, 200)

        self.assertEqual(self.client.get("/admin/users").status_code, 403)
        self.assertEqual(self.client.get("/api/admin/users").status_code, 403)

    def test_unauthenticated_and_logout_protection(self) -> None:
        # Public landing page renders at "/" without any login or signup form.
        landing_resp = self.client.get("/", follow_redirects=False)
        self.assertEqual(landing_resp.status_code, 200)
        landing_html = landing_resp.get_data(as_text=True)
        self.assertIn("Connected Fleet Telemetry", landing_html)
        self.assertIn("SMART FLEET MONITORING &amp; PREDICTIVE MAINTENANCE", landing_html)
        self.assertIn(
            "Real-time fleet intelligence, vehicle health monitoring, automated fault detection "
            "and predictive maintenance for modern commercial fleets.",
            landing_html,
        )
        self.assertIn("fleet-highway.mp4", landing_html)
        self.assertIn('href="/login"', landing_html)
        self.assertIn('href="/signup"', landing_html)
        self.assertNotIn("<form", landing_html.lower())

        for path in ("/driver", "/vehicles", "/alerts", "/reports", "/simulation", "/admin/users"):
            resp = self.client.get(path, follow_redirects=False)
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/login", resp.headers["Location"])
        self.assertEqual(self.client.get("/api/driver/my-vehicle").status_code, 401)
        self.assertEqual(self.client.get("/api/vehicles").status_code, 401)

    def test_admin_dashboard_session_survives_transient_db_error_and_secret_key_persists(self) -> None:
        import sqlite3

        login_resp, _ = self._login("admin@fleet.test", "Admin!Password1")
        self.assertEqual(login_resp.status_code, 302)
        self.assertEqual(login_resp.headers["Location"], "/")

        # Authenticated Admin can call all four dashboard polling endpoints.
        for endpoint in (
            "/api/dashboard",
            "/api/health",
            "/api/alerts?status=Open",
            "/api/telemetry/trends?limit=30",
        ):
            self.assertEqual(self.client.get(endpoint).status_code, 200, endpoint)

        # Transient SQLite error during session lookup returns 503 and preserves session.
        with mock.patch.object(
            auth_service,
            "get_user_by_id",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            transient_resp = self.client.get("/api/dashboard")
            self.assertEqual(transient_resp.status_code, 503)

        # Next request with the same cookie must still be authenticated (not 401).
        recovered_resp = self.client.get("/api/dashboard")
        self.assertEqual(recovered_resp.status_code, 200)

        # Persisted SECRET_KEY stays identical across calls when env var is unset.
        with mock.patch.dict(os.environ, {"FLASK_SECRET_KEY": ""}, clear=False):
            key1 = app_module._load_or_create_secret_key()
            key2 = app_module._load_or_create_secret_key()
        self.assertEqual(key1, key2)
        self.assertGreaterEqual(len(key1), 32)

    def test_my_profile_view_edit_photo_and_password_change(self) -> None:
        import io

        # Unauthenticated users are blocked from /profile and /api/profile.
        self.assertEqual(self.client.get("/profile", follow_redirects=False).status_code, 302)
        self.assertEqual(self.client.get("/api/profile").status_code, 401)

        # Create a Driver assigned to CF-1001 and sign in.
        auth_service.create_user(
            full_name="Arjun Driver",
            email="arjun.profile@fleet.test",
            password="Initial!Pass1",
            role=auth_service.ROLE_DRIVER,
            assigned_vehicle_id="CF-1001",
        )
        self._login("arjun.profile@fleet.test", "Initial!Pass1")

        # Profile page renders real DB data and sidebar link; no password_hash exposed.
        page_resp = self.client.get("/profile")
        self.assertEqual(page_resp.status_code, 200)
        page_html = page_resp.get_data(as_text=True)
        csrf = _extract_csrf(page_html)
        headers = {"X-CSRF-Token": csrf}
        self.assertIn("Arjun Driver", page_html)
        self.assertIn("arjun.profile@fleet.test", page_html)
        self.assertIn("arjun.profile", page_html)
        self.assertIn("CF-1001", page_html)
        self.assertIn("My Profile", page_html)

        api_user = self.client.get("/api/profile").get_json()["user"]
        self.assertEqual(api_user["username"], "arjun.profile")
        self.assertEqual(api_user["role"], "driver")
        self.assertEqual(api_user["assigned_vehicle_id"], "CF-1001")
        self.assertNotIn("password_hash", api_user)
        self.assertIsNotNone(api_user["created_at"])

        # Editing name succeeds; tampered role/email/vehicle fields are ignored.
        upd = self.client.post(
            "/api/profile",
            headers=headers,
            json={
                "full_name": "Arjun Kumar",
                "role": "admin",
                "email": "hacked@fleet.test",
                "assigned_vehicle_id": "CF-1002",
            },
        )
        self.assertEqual(upd.status_code, 200)
        updated_user = upd.get_json()["user"]
        self.assertEqual(updated_user["full_name"], "Arjun Kumar")
        self.assertEqual(updated_user["role"], "driver")
        self.assertEqual(updated_user["email"], "arjun.profile@fleet.test")
        self.assertEqual(updated_user["assigned_vehicle_id"], "CF-1001")

        # Profile photo upload validates real image bytes and removes cleanly.
        avatar_dir = os.path.join(self.tmpdir.name, "avatars")
        with mock.patch.object(app_module, "AVATAR_UPLOAD_DIR", avatar_dir):
            bad_ext = self.client.post(
                "/api/profile/photo",
                headers=headers,
                data={"photo": (io.BytesIO(b"not an image"), "evil.txt")},
                content_type="multipart/form-data",
            )
            self.assertEqual(bad_ext.status_code, 400)

            spoofed = self.client.post(
                "/api/profile/photo",
                headers=headers,
                data={"photo": (io.BytesIO(b"not a real png"), "fake.png")},
                content_type="multipart/form-data",
            )
            self.assertEqual(spoofed.status_code, 400)

            png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
            good_up = self.client.post(
                "/api/profile/photo",
                headers=headers,
                data={"photo": (io.BytesIO(png_bytes), "me.png")},
                content_type="multipart/form-data",
            )
            self.assertEqual(good_up.status_code, 200)
            saved_photo = good_up.get_json()["user"]["profile_photo"]
            self.assertIsNotNone(saved_photo)
            self.assertTrue(os.path.isfile(os.path.join(avatar_dir, saved_photo)))

            removed = self.client.delete("/api/profile/photo", headers=headers)
            self.assertEqual(removed.status_code, 200)
            self.assertIsNone(removed.get_json()["user"]["profile_photo"])
            self.assertFalse(os.path.exists(os.path.join(avatar_dir, saved_photo)))

        # Password change enforces current password, strength, and updates hash.
        self.assertEqual(
            self.client.post(
                "/api/profile/password",
                headers=headers,
                json={
                    "current_password": "Wrong!Password1",
                    "new_password": "NewStrong!Pass2",
                    "confirm_password": "NewStrong!Pass2",
                },
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/profile/password",
                headers=headers,
                json={
                    "current_password": "Initial!Pass1",
                    "new_password": "weak",
                    "confirm_password": "weak",
                },
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/profile/password",
                headers=headers,
                json={
                    "current_password": "Initial!Pass1",
                    "new_password": "Initial!Pass1",
                    "confirm_password": "Initial!Pass1",
                },
            ).status_code,
            400,
        )
        pw_ok = self.client.post(
            "/api/profile/password",
            headers=headers,
            json={
                "current_password": "Initial!Pass1",
                "new_password": "NewStrong!Pass2",
                "confirm_password": "NewStrong!Pass2",
            },
        )
        self.assertEqual(pw_ok.status_code, 200)
        self.assertIn("csrf_token", pw_ok.get_json())

        # Old password rejected, new password authenticates cleanly.
        self.assertIsNone(auth_service.authenticate_user("arjun.profile@fleet.test", "Initial!Pass1")[0])
        self.assertIsNotNone(auth_service.authenticate_user("arjun.profile@fleet.test", "NewStrong!Pass2")[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
