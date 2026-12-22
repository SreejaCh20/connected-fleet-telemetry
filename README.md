# Connected Fleet Telemetry & Condition-Based Maintenance Platform

A beginner-friendly fleet monitoring platform built with **Python, Flask, SQLite, HTML/CSS/JavaScript**, Python generator-based sensor simulation, role-based authentication, and optional **AWS cloud integration** (`app_aws.py`).

It works completely out of the box in **LOCAL MODE** (no AWS credentials needed) and supports **AWS MODE** when configured via environment variables.

---

## Features
- **Multi-vehicle management:** Register, search, filter, inspect, edit, and deactivate multiple vehicles (duplicate Vehicle IDs and registration numbers prevented; history always preserved).
- **Sensor simulation (`simulator.py`):** Python generator (`yield` / `yield from`) streaming realistic `engine_temperature`, `engine_health`, `battery_voltage`, and `usage_hours` for every active vehicle. Supports `healthy`, `thermal_fault`, `battery_fault`, and explicit `engine_fault` scenarios.
- **Health scoring & fault detection (`health_calculator.py`):** Weighted `0–100` score (`40%` engine health, `30%` temperature, `20%` battery voltage, `10%` usage hours), classifies `Healthy`, `Warning`, and `Critical`, detects faults, and stores history in SQLite.
- **Alert management (`alert_service.py`):** Displays vehicle ID and vehicle name, prevents duplicate `Open` alerts for the same vehicle/fault, supports `Critical`, `Warning`, and `Info` severity, search/filtering, and alert resolution (allowing re-alerting after resolution).
- **Fleet dashboard & charts:** Dark-navy command center with KPIs, average health ring, health distribution donut chart, temperature & battery voltage comparison charts, recent alerts, and individual vehicle health cards.
- **Vehicle details page:** Metadata editor, activate/deactivate toggle, temperature/voltage/engine-health SVG line charts, usage history, faults, and related alerts.
- **Reports & CSV export:** Fleet health summary, fault distribution chart, critical/warning lists, telemetry summaries, and downloadable CSV reports for vehicles and alerts.
- **Simulation management UI:** Safe single-instance Start / Stop / Run Single Cycle controls inside Flask (Admin only).
- **Security & RBAC (`auth_service.py`):** Werkzeug password hashing, HttpOnly/SameSite sessions, session rotation, CSRF protection, public signup restricted to `Fleet Manager`, CLI/env admin provisioning (no default admin password), and Admin user management (`/admin/users`).
- **AWS integration (`app_aws.py`):** Optional DynamoDB, SNS critical notifications, AWS IoT Core MQTT publishing, CloudWatch fleet metrics, and Lambda-ready reusable handlers.

---

## Technologies Used
- **Backend:** Python 3.13, Flask 3.1, Flask-CORS, Werkzeug
- **Database:** SQLite (`fleet.db`) in LOCAL MODE; Amazon DynamoDB in AWS MODE
- **Frontend:** HTML5, CSS3, Vanilla JavaScript, inline responsive SVG charts (no external CDN required)
- **Cloud (optional):** `boto3` (DynamoDB, SNS, IoT Core, CloudWatch, Lambda-ready handlers)
- **Testing:** Python `unittest`

---

## Project Structure
```text
connected-fleet-telemetry/
├── app.py                     # Flask routes, auth/RBAC/CSRF, APIs, CSV exports
├── app_aws.py                 # Optional AWS integration (DynamoDB, SNS, IoT, CloudWatch, Lambda)
├── auth_service.py            # Password hashing, login/signup validation, admin CLI
├── database.py                # SQLite schema, safe migrations, indexes, query helpers
├── simulator.py               # Generator-based sensor simulator & background controller
├── health_calculator.py       # Weighted health scoring, fault detection, history queries
├── alert_service.py           # Alert creation, deduplication, resolution, filtering
├── fleet.db                   # SQLite database (auto-created, existing records preserved)
├── requirements.txt           # Python dependencies
├── README.md                  # Documentation
├── static/
│   ├── css/style.css          # Dark fleet monitoring stylesheet
│   └── js/
│       ├── charts.js          # Zero-dependency SVG charts (bar, line, donut)
│       ├── dashboard.js       # Dashboard + Vehicles list + shared helpers
│       ├── alerts.js          # Alerts search, filtering, and resolution
│       ├── fleet_pages.js     # Add Vehicle, Vehicle Details, Reports, Simulation pages
│       ├── auth.js            # Login & Signup password toggles / validation
│       └── admin_users.js     # Admin user management
├── templates/
│   ├── _sidebar.html          # Shared sidebar navigation partial
│   ├── index.html             # Fleet Dashboard (/)
│   ├── login.html             # Login (/login)
│   ├── signup.html            # Fleet Manager Signup (/signup)
│   ├── vehicles.html          # Vehicle List & Quick Register (/vehicles)
│   ├── vehicle_add.html       # Full Add Vehicle Form (/vehicles/add)
│   ├── vehicle_detail.html    # Vehicle Details & Charts (/vehicles/<vehicle_id>)
│   ├── alerts.html            # Alerts Management (/alerts)
│   ├── reports.html           # Reports & CSV Export (/reports)
│   ├── simulation.html        # Simulation Management (/simulation)
│   ├── admin_users.html       # Admin User Management (/admin/users)
│   └── error.html             # Styled error page (403 / CSRF)
├── test_simulator.py
├── test_health_calculator.py
├── test_alert_service.py
├── test_app.py
├── test_auth.py
└── test_project_complete.py
```

---

## Setup & Installation (Windows PowerShell)

```powershell
# 1. Create virtual environment (if not already present)
python -m venv .venv

# 2. Install dependencies
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 3. Initialize or safely upgrade SQLite database (preserves existing records)
.\.venv\Scripts\python.exe database.py

# 4. Create your first Admin account (interactive, password hidden)
.\.venv\Scripts\python.exe auth_service.py create-admin
```

*(Alternatively, set `ADMIN_FULL_NAME`, `ADMIN_EMAIL`, and `ADMIN_PASSWORD` and run `.\.venv\Scripts\python.exe auth_service.py create-admin --from-env`.)*

---

## Running the Application

```powershell
# Set a strong secret key so sessions persist across restarts
$env:FLASK_SECRET_KEY = (.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))")

# Start Flask in LOCAL MODE (default: http://127.0.0.1:5000)
.\.venv\Scripts\python.exe app.py
```

Open `http://127.0.0.1:5000/login` in your browser.
- **Admin login** redirects to `/admin/users`.
- **Fleet Manager signup** is available at `/signup` and redirects to `/` after login.

---

## Running the Sensor Simulator (CLI)

```powershell
# Run one telemetry cycle for all active vehicles
.\.venv\Scripts\python.exe simulator.py

# Run continuously at default 30-second interval (Ctrl+C to stop)
.\.venv\Scripts\python.exe simulator.py --interval

# Run continuously every 5 seconds for live demo
.\.venv\Scripts\python.exe simulator.py --interval 5
```

You can also start, stop, or run a single simulation cycle from the **Simulation** page (`/simulation`) when logged in as Admin.

---

## How Health Calculation & Alerts Work
- **Weights:** Engine Health `40%`, Engine Temperature `30%`, Battery Voltage `20%`, Usage Hours `10%`.
- **Fault Thresholds:**
  - `thermal_fault`: Warning `>= 98°C` (or `<= 55°C`), Critical `>= 115°C`
  - `battery_fault`: Warning `<= 12.6V` (or `>= 14.7V`), Critical `<= 11.8V` (or `>= 15.0V`)
  - `engine_condition`: Warning `<= 75%`, Critical `<= 50%`
  - `high_usage`: Advisory Warning `>= 3000h`
- **Overall Classification:** `Healthy` (`>= 80`), `Warning` (`55–79.99` or active Warning fault), `Critical` (`< 55` or active Critical fault).
- **Alerts:** Automatically deduplicated per `(vehicle_id, alert_type)` while `Open`. Once marked `Resolved`, a fresh alert can be raised if the fault persists.

---

## AWS Configuration (`app_aws.py`)

No AWS resources are created automatically during startup. To enable **AWS MODE**:

1. **Create the DynamoDB tables** (explicit one-time step after setting valid AWS credentials):
   ```powershell
   $env:AWS_REGION = "us-east-1"
   $env:AWS_ACCESS_KEY_ID = "YOUR_ACCESS_KEY"
   $env:AWS_SECRET_ACCESS_KEY = "YOUR_SECRET_KEY"
   .\.venv\Scripts\python.exe -c "import app_aws; print(app_aws.create_dynamodb_tables())"
   ```
   Tables created (on-demand `PAY_PER_REQUEST`):
   - `FleetVehicles` (PK: `vehicle_id`)
   - `VehicleTelemetry` (PK: `vehicle_id`, SK: `timestamp`)
   - `VehicleHealth` (PK: `vehicle_id`, SK: `timestamp`)
   - `VehicleAlerts` (PK: `alert_id`)

2. **Optional SNS / IoT Core / CloudWatch configuration:**
   ```powershell
   $env:AWS_MODE = "aws"
   $env:AWS_SNS_TOPIC_ARN = "arn:aws:sns:us-east-1:ACCOUNT_ID:fleet-critical-alerts"
   $env:AWS_IOT_ENDPOINT = "your-endpoint-ats.iot.us-east-1.amazonaws.com"
   $env:CLOUDWATCH_NAMESPACE = "ConnectedFleetTelemetry"
   ```
   - **IoT Core topic format:** `fleet/vehicles/<vehicle_id>/telemetry`
   - **SNS notifications:** Sent **only** for `Critical` faults.
   - **Lambda-ready handlers:** `app_aws.lambda_evaluate_vehicle(event, context)` and `app_aws.lambda_process_alerts(event, context)`.
   - Never commit AWS credentials to GitHub or put them in frontend code.

---

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

All tests use isolated temporary SQLite databases and mocked AWS clients, so `fleet.db` is never modified and no AWS account is required to run tests.
