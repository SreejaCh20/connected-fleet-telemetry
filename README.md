# Connected Fleet Telemetry & Condition-Based Maintenance Platform

A full-stack commercial fleet monitoring platform built with **Python, Flask, SQLite, HTML/CSS/JavaScript**, Python generator-based sensor simulation, 3-role authentication (`Admin`, `Fleet Manager`, `Driver`), and **AWS cloud integration** (**Amazon DynamoDB**, **Amazon SNS**, **AWS IoT Core**, **CloudWatch**, and **Lambda-ready handlers**).

It runs out of the box in **LOCAL MODE** (SQLite only, no AWS credentials needed) and supports **AWS MODE** on **Amazon EC2** using an attached IAM role — mirroring live telemetry, health evaluations, alerts, and user logins into DynamoDB and emailing **Critical** alert notifications via SNS.

---

## Key Features

- **Public Landing, Login & Signup Pages:**
  - `/` renders a standalone public landing page with a full-screen looping highway video background (`static/videos/fleet-highway.mp4`), centered hero copy with subtle entrance animations, and fixed top-right **Login** / **Sign Up** buttons.
  - `/login` and `/signup` display clean, centered forms over a static dark charcoal/graphite background with eye/eye-off password toggles and **Back to Home** navigation.
- **3-Role Security & RBAC (`auth_service.py`):**
  - **Admin:** Full fleet dashboard, vehicle management, alerts & resolution, reports & CSV exports, simulation management, and user/role/vehicle assignment (`/admin/users`). Lands on `/` after login.
  - **Fleet Manager:** Full fleet dashboard, vehicle management, alerts & resolution, reports & CSV exports, and simulation management (`/simulation`). Lands on `/` after login. Blocked from Admin user management (`403`).
  - **Driver:** Strictly isolated to their **assigned vehicle only** (`/driver` My Vehicle Dashboard). Public signup always creates a **Driver** account (never Admin or Fleet Manager).
  - Security includes Werkzeug password hashing, HttpOnly/SameSite cookies, persisted `FLASK_SECRET_KEY` (via env var or untracked `data/.flask_secret_key`), session rotation on login, transient SQLite error resilience (`503` instead of clearing sessions), and CSRF protection on all state-changing routes.
- **My Profile (`/profile`):** Available to all three roles. Shows avatar/profile photo, full name, email address, username (derived from email), role badge, assigned vehicle (for Drivers), and account creation date. Supports editing display name, uploading/removing validated profile photos (PNG/JPG/WEBP, max 2 MB, magic-byte checked), and changing passwords.
- **Multi-Vehicle Management (`12` demo vehicles `CF-1001`–`CF-1012`):** Register, search, filter, inspect, edit, and deactivate vehicles safely (duplicate Vehicle IDs and registration numbers rejected; historical telemetry, health scores, and alerts preserved).
- **Generator-Based Sensor Simulator (`simulator.py`):** Uses Python generators (`yield` / `yield from`) to stream realistic `engine_temperature`, `engine_health`, `battery_voltage`, and `usage_hours` for all active vehicles (`healthy`, `thermal_fault`, and `battery_fault` profiles). Includes thread-safe single-instance background simulation controls (`start_background_simulation`, `stop_background_simulation`, `run_single_cycle_with_updates`, `get_simulation_status`).
- **Health Scoring & Fault Detection (`health_calculator.py`):** Weighted `0–100` score (`40%` engine health, `30%` temperature, `20%` battery voltage, `10%` usage hours), classifies `Healthy`, `Warning`, and `Critical`, detects faults, builds maintenance recommendations, and saves evaluation history.
- **Alert Management (`alert_service.py`):** Displays vehicle ID and model, prevents duplicate `Open` alerts for the same `(vehicle_id, alert_type)`, supports `Critical`, `Warning`, and `Info` severities, search/filtering, and alert resolution (re-enabling future alerts if the fault recurs).
- **Obsidian & Burnished Copper Command Center UI:**
  - Live telemetry polling every 3 seconds with LIVE/PAUSED status badge (derived from actual SQLite `MAX(recorded_at)` freshness).
  - Zero-dependency responsive SVG charts (`static/js/charts.js`): live Engine Temperature, Battery Voltage, and Engine Health line charts, Fleet Health Distribution donut chart, Vehicle Health Comparison bar chart, and Alert Distribution bar chart (fleet-wide or per-vehicle scope).
  - Persistent **Recent Telemetry** modal popup (latest 20 SQLite records + trend graphs) and **Evaluate & Save** instant card/chart updates with toast feedback.
- **Reports & CSV Export:** Fleet health analytics, critical/warning vehicle lists, fault summaries, and downloadable CSV reports for vehicles and alerts.
- **AWS Cloud Integration (`dynamodb.py` & `app_aws.py`):**
  - **DynamoDB Dual-Write (`AWS_MODE=aws`):** Automatically mirrors live telemetry, health evaluations, alerts, and user accounts/logins (`last_login_at`, hashed passwords only) into Amazon DynamoDB alongside SQLite without breaking local mode.
  - **EC2 IAM Role Auth:** Uses the default `boto3` credential chain (IMDSv2) — no hardcoded access keys or secret keys.
  - **Amazon SNS Email Alerts:** Sends email notifications for newly created **Critical** alerts from both **Evaluate & Save** and simulator cycles when `AWS_SNS_TOPIC_ARN` is configured.
  - **Optional IoT Core, CloudWatch & Lambda:** MQTT topic publishing (`fleet/vehicles/<vehicle_id>/telemetry`), fleet health metrics, and reusable Lambda-compatible handlers.

---

## Technologies Used

- **Backend:** Python 3.9+ (tested on 3.11/3.13; `from __future__ import annotations` enabled), Flask 3.1, Flask-CORS, Werkzeug, Gunicorn (EC2)
- **Databases:** SQLite (`fleet.db`, WAL mode) for local & primary operations; **Amazon DynamoDB** (`dynamodb.py`) for AWS cloud mirroring
- **Frontend:** HTML5, CSS3 (Obsidian, Graphite, Burnished Copper & Warm Ivory theme), Vanilla JavaScript, zero-dependency inline SVG charts
- **Cloud (optional):** `boto3` (DynamoDB, SNS, IoT Core, CloudWatch, Lambda-ready handlers)
- **Testing:** Python `unittest` (`46` automated tests)

---

## Project Structure

```text
connected-fleet-telemetry/
├── app.py                     # Flask routes, auth/RBAC/CSRF, APIs, profile, CSV exports
├── app_aws.py                 # AWS integration (DynamoDB, SNS, IoT Core, CloudWatch, Lambda)
├── dynamodb.py                # Dedicated DynamoDB module (IAM role auth, batch writes, FleetUsers, CLI)
├── auth_service.py            # Password hashing, signup/login, profile updates, Driver assignment, admin CLI
├── database.py                # SQLite schema, safe migrations, indexes, demo vehicle seeding
├── simulator.py               # Generator-based sensor simulator & single-instance background controller
├── health_calculator.py       # Weighted health scoring, fault detection, history queries
├── alert_service.py           # Alert creation, deduplication, resolution, filtering
├── fleet.db                   # Local SQLite database (ignored by git)
├── requirements.txt           # Python dependencies
├── README.md                  # Project documentation
├── static/
│   ├── css/style.css          # Complete Obsidian + Graphite + Copper + Ivory stylesheet
│   ├── images/fleet-hero.jpg  # Fallback poster image for landing page video
│   ├── videos/fleet-highway.mp4 # Local looping highway background video for landing page
│   └── js/
│       ├── charts.js          # Zero-dependency SVG charts (line, bar, donut)
│       ├── dashboard.js       # Fleet dashboard, live polling, Recent Telemetry modal, Evaluate & Save
│       ├── driver.js          # Isolated Driver My Vehicle dashboard
│       ├── alerts.js          # Alerts search, filtering, and resolution
│       ├── fleet_pages.js     # Add Vehicle, Vehicle Details, Reports, Simulation pages
│       ├── auth.js            # Login & Signup password toggles / client validation
│       ├── profile.js         # My Profile name update, photo upload/remove, password change
│       └── admin_users.js     # Admin user management, roles & Driver vehicle assignment
├── templates/
│   ├── _sidebar.html          # Shared role-aware sidebar with avatar & My Profile link
│   ├── landing.html           # Public landing page (/)
│   ├── login.html             # Login page (/login)
│   ├── signup.html            # Public Driver signup page (/signup)
│   ├── index.html             # Admin & Fleet Manager Fleet Dashboard (/)
│   ├── driver_dashboard.html  # Driver My Vehicle Dashboard (/driver)
│   ├── profile.html           # My Profile (/profile)
│   ├── vehicles.html          # Vehicle List & Search (/vehicles)
│   ├── vehicle_add.html       # Add Vehicle Form (/vehicles/add)
│   ├── vehicle_detail.html    # Vehicle Details & Charts (/vehicles/<vehicle_id>)
│   ├── alerts.html            # Alerts Management (/alerts)
│   ├── reports.html           # Reports & CSV Export (/reports)
│   ├── simulation.html        # Simulation Management (/simulation)
│   ├── admin_users.html       # Admin User Management (/admin/users)
│   └── error.html             # Styled error page (403 / CSRF)
├── screenshots/                 # Project screenshots
│   ├── dashboard.png
│   ├── live-monitoring.png
│   ├── alerts.png
│   ├── analytics.png
│   ├── maintenance.png
│   └── ...
├── test_simulator.py
├── test_health_calculator.py
├── test_alert_service.py
├── test_app.py
├── test_auth.py
└── test_project_complete.py
```

---

## Local Setup (Windows PowerShell)

```powershell
# 1. Create virtual environment
python -m venv .venv

# 2. Install dependencies
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 3. Initialize SQLite database and idempotently seed 12 demo vehicles (CF-1001 to CF-1012)
.\.venv\Scripts\python.exe database.py --seed-vehicles

# 4. Create your first Admin account (interactive, hidden password)
.\.venv\Scripts\python.exe auth_service.py create-admin
```

*(Or set `ADMIN_FULL_NAME`, `ADMIN_EMAIL`, and `ADMIN_PASSWORD` and run `.\.venv\Scripts\python.exe auth_service.py create-admin --from-env`.)*

### Run Locally (`LOCAL MODE`)

```powershell
# Start Flask (http://127.0.0.1:5000)
.\.venv\Scripts\python.exe app.py
```

In a second terminal, start the sensor simulator:

```powershell
# Run one telemetry cycle for all active vehicles
.\.venv\Scripts\python.exe simulator.py

# Or run continuously (default: 30s; Ctrl+C to stop)
.\.venv\Scripts\python.exe simulator.py --interval 5
```

- Public landing page: `http://127.0.0.1:5000/`
- Login: `http://127.0.0.1:5000/login` (Admin & Fleet Manager → `/`, Driver → `/driver`)
- Public Driver signup: `http://127.0.0.1:5000/signup`
- My Profile (all roles): `http://127.0.0.1:5000/profile`
- Simulation Management (Admin & Fleet Manager): `http://127.0.0.1:5000/simulation`

---

## AWS Cloud Integration (DynamoDB + SNS on EC2)

### DynamoDB Tables

All vehicle tables share partition key **`vehicle_id` (`S`)**, plus `FleetUsers` for user accounts and login timestamps:

| Table | Partition Key | Purpose |
| --- | --- | --- |
| `FleetVehicles` | `vehicle_id` (`S`) | Registered vehicle metadata |
| `VehicleTelemetry` | `vehicle_id` (`S`) | Live simulated sensor readings (optional SK: `timestamp`) |
| `VehicleHealth` | `vehicle_id` (`S`) | Health scores, statuses, faults (optional SK: `timestamp`) |
| `VehicleAlerts` | `vehicle_id` (`S`) | Generated alerts (optional SK: `timestamp` or `alert_id`) |
| `FleetUsers` | `user_id` (`S`) | Mirrored user accounts (hashed passwords only) & `last_login_at` |

### EC2 Deployment Steps (IAM Role Authentication)

1. Attach an **IAM Role** to your EC2 instance with DynamoDB permissions (`PutItem`, `GetItem`, `Query`, `Scan`, `BatchWriteItem`, `DescribeTable`, `ListTables`, and optionally `CreateTable`) and `sns:Publish` on your SNS topic ARN. **Never hardcode AWS keys.**
2. Install packages (Python 3.11 recommended) and configure environment variables:
   ```bash
   cd /home/ec2-user/connected-fleet-telemetry
   python3.11 -m venv .venv311
   source .venv311/bin/activate
   pip install -r requirements.txt gunicorn

   export AWS_MODE=aws
   export AWS_REGION=ap-south-1
   export AWS_SNS_TOPIC_ARN=arn:aws:sns:<REGION>:<YOUR-ACCOUNT-ID>:<TOPIC-NAME>
   ```
   > **Note:** `AWS_SNS_TOPIC_ARN` must be the **Topic ARN** (ending with the topic name, **not** the Subscription ARN with a UUID suffix).
3. Verify connectivity and initialize `FleetUsers` once:
   ```bash
   python3 dynamodb.py --create-users-table
   python3 dynamodb.py --check
   python3 dynamodb.py --describe
   ```
4. Configure systemd drop-in (if running via `connected-fleet.service`):
   ```bash
   sudo mkdir -p /etc/systemd/system/connected-fleet.service.d
   sudo tee /etc/systemd/system/connected-fleet.service.d/aws.conf > /dev/null <<'EOF'
   [Service]
   Environment="AWS_MODE=aws"
   Environment="AWS_REGION=ap-south-1"
   Environment="AWS_SNS_TOPIC_ARN=arn:aws:sns:<REGION>:<YOUR-ACCOUNT-ID>:<TOPIC-NAME>"
   EOF
   sudo systemctl daemon-reload
   sudo systemctl restart connected-fleet.service
   ```
5. Start the live simulator in a second SSH terminal:
   ```bash
   cd /home/ec2-user/connected-fleet-telemetry
   source .venv311/bin/activate
   export AWS_MODE=aws
   export AWS_REGION=ap-south-1
   export AWS_SNS_TOPIC_ARN=arn:aws:sns:<REGION>:<YOUR-ACCOUNT-ID>:<TOPIC-NAME>
   python3 simulator.py --interval 5
   ```

*(When running without systemd, start the web server with `gunicorn --bind 0.0.0.0:5000 --workers 1 --threads 4 app:app`.)*

---

## How Health Calculation, Alerts & SNS Work

- **Evaluate & Save:** Reads the vehicle's latest telemetry from SQLite, computes a weighted health score and detects faults (`health_calculator.py`), saves to `health_scores` (and DynamoDB `VehicleHealth`), raises any new `Open` alert (`alert_service.py` → SQLite `alerts` + DynamoDB `VehicleAlerts`), sends an **SNS email if a new `Critical` alert was created**, and immediately refreshes the dashboard card and charts.
- **Weights:** Engine Health `40%`, Engine Temperature `30%`, Battery Voltage `20%`, Usage Hours `10%`.
- **Fault Thresholds:**
  - `thermal_fault`: Warning `>= 98°C` (or `<= 55°C`), Critical `>= 115°C`
  - `battery_fault`: Warning `<= 12.6V` (or `>= 14.7V`), Critical `<= 11.8V` (or `>= 15.0V`)
  - `engine_condition`: Warning `<= 75%`, Critical `<= 50%`
  - `high_usage`: Warning `>= 3000h`
- **Overall Classification:** `Healthy` (`>= 80`), `Warning` (`55–79.99` or active Warning fault), `Critical` (`< 55` or active Critical fault).
- **Alert Deduplication:** Only one `Open` alert per `(vehicle_id, alert_type)` is created at a time. Resolving an alert allows a fresh alert (and SNS email, if Critical) to trigger if the fault persists.

---

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

All `46` tests run against isolated temporary SQLite databases and mocked AWS clients — `fleet.db` is never modified and no AWS account is required to run the test suite.

---

## Security Notes

- Never commit `fleet.db`, `.env`, `data/.flask_secret_key`, `static/uploads/avatars/`, or AWS credentials to GitHub (all listed in `.gitignore`).
- On EC2, always prefer an attached **IAM Role** over hardcoded `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`.
