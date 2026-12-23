"""SQLite database configuration and initialization for Connected Fleet Platform."""

import os
import sqlite3
from typing import Any, Optional, Sequence

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("FLEET_DB_PATH") or os.path.join(BASE_DIR, "fleet.db")

# Optional vehicle columns added safely without recreating existing tables.
_EXTRA_VEHICLE_COLUMNS = (
    ("manufacturer", "TEXT"),
    ("vehicle_type", "TEXT"),
    ("fuel_type", "TEXT"),
    ("manufacturing_year", "INTEGER"),
    ("description", "TEXT"),
)


def get_db_connection(db_path: str = DB_PATH) -> sqlite3.Connection:
    """Create and return a SQLite connection with foreign keys and busy timeout."""
    try:
        conn = sqlite3.connect(db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 15000;")
        return conn
    except sqlite3.Error as exc:
        raise sqlite3.Error(f"Failed to connect to database '{db_path}': {exc}") from exc


def init_db(db_path: str = DB_PATH) -> None:
    """Initialize the fleet database and safely migrate missing columns/indexes.

    Existing records are always preserved. Tables are never dropped or recreated.
    """
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = get_db_connection(db_path)
        cursor = conn.cursor()

        # WAL mode allows the web server to read smoothly while the simulator writes.
        try:
            cursor.execute("PRAGMA journal_mode = WAL;")
        except sqlite3.Error:
            pass

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS vehicles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vehicle_id TEXT UNIQUE NOT NULL,
                vehicle_model TEXT NOT NULL,
                registration_number TEXT,
                status TEXT DEFAULT 'Active',
                manufacturer TEXT,
                vehicle_type TEXT,
                fuel_type TEXT,
                manufacturing_year INTEGER,
                description TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        # Safely add new columns to an existing fleet.db created with the older schema.
        existing_cols = {
            row["name"] for row in cursor.execute("PRAGMA table_info(vehicles)").fetchall()
        }
        for col_name, col_type in _EXTRA_VEHICLE_COLUMNS:
            if col_name not in existing_cols:
                cursor.execute(f"ALTER TABLE vehicles ADD COLUMN {col_name} {col_type};")

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vehicle_id TEXT NOT NULL,
                engine_temperature REAL,
                engine_health REAL,
                battery_voltage REAL,
                usage_hours REAL,
                recorded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (vehicle_id) REFERENCES vehicles(vehicle_id)
                    ON DELETE CASCADE
                    ON UPDATE CASCADE
            );
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS health_scores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vehicle_id TEXT NOT NULL,
                health_score REAL,
                risk_level TEXT,
                recommendation TEXT,
                calculated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (vehicle_id) REFERENCES vehicles(vehicle_id)
                    ON DELETE CASCADE
                    ON UPDATE CASCADE
            );
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vehicle_id TEXT NOT NULL,
                alert_type TEXT,
                message TEXT,
                severity TEXT,
                status TEXT DEFAULT 'Open',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (vehicle_id) REFERENCES vehicles(vehicle_id)
                    ON DELETE CASCADE
                    ON UPDATE CASCADE
            );
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin', 'fleet_manager', 'driver')),
                assigned_vehicle_id TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                FOREIGN KEY (assigned_vehicle_id) REFERENCES vehicles(vehicle_id)
                    ON DELETE SET NULL
                    ON UPDATE CASCADE
            );
            """
        )

        # Safely migrate older users tables to replace 'user' with 'driver'
        # and add assigned_vehicle_id without losing any user records.
        users_sql_row = cursor.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'users'"
        ).fetchone()
        user_cols = {
            row["name"] for row in cursor.execute("PRAGMA table_info(users)").fetchall()
        }
        needs_users_migration = (
            users_sql_row
            and users_sql_row["sql"]
            and (
                "'driver'" not in users_sql_row["sql"]
                or "assigned_vehicle_id" not in user_cols
            )
        )
        if needs_users_migration:
            assigned_expr = (
                "assigned_vehicle_id" if "assigned_vehicle_id" in user_cols else "NULL"
            )
            conn.commit()
            cursor.execute("PRAGMA foreign_keys = OFF;")
            cursor.execute(
                """
                CREATE TABLE users_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    full_name TEXT NOT NULL,
                    email TEXT UNIQUE NOT NULL COLLATE NOCASE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('admin', 'fleet_manager', 'driver')),
                    assigned_vehicle_id TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                    FOREIGN KEY (assigned_vehicle_id) REFERENCES vehicles(vehicle_id)
                        ON DELETE SET NULL
                        ON UPDATE CASCADE
                );
                """
            )
            cursor.execute(
                f"""
                INSERT INTO users_new (
                    id, full_name, email, password_hash, role,
                    assigned_vehicle_id, created_at, is_active
                )
                SELECT id, full_name, email, password_hash,
                       CASE WHEN LOWER(role) = 'user' THEN 'driver' ELSE LOWER(role) END,
                       {assigned_expr}, created_at, is_active
                FROM users;
                """
            )
            cursor.execute("DROP TABLE users;")
            cursor.execute("ALTER TABLE users_new RENAME TO users;")
            conn.commit()
            cursor.execute("PRAGMA foreign_keys = ON;")

        # Safely add optional profile_photo column to existing users tables.
        user_cols = {
            row["name"] for row in cursor.execute("PRAGMA table_info(users)").fetchall()
        }
        if "profile_photo" not in user_cols:
            cursor.execute("ALTER TABLE users ADD COLUMN profile_photo TEXT;")

        # Prevent assigning the same vehicle to multiple active Drivers.
        cursor.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_active_driver_vehicle
            ON users (assigned_vehicle_id)
            WHERE role = 'driver' AND is_active = 1 AND assigned_vehicle_id IS NOT NULL;
            """
        )

        # Indexes to keep multi-vehicle queries fast and prevent duplicate registrations.
        cursor.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_vehicles_reg_number_unique
            ON vehicles (UPPER(TRIM(registration_number)))
            WHERE registration_number IS NOT NULL AND TRIM(registration_number) != '';
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_telemetry_vehicle_time
            ON telemetry (vehicle_id, recorded_at DESC, id DESC);
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_health_scores_vehicle_id
            ON health_scores (vehicle_id, id DESC);
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_alerts_vehicle_status
            ON alerts (vehicle_id, status, alert_type);
            """
        )

        conn.commit()
        print(f"Database initialized successfully at: {db_path}")
    except sqlite3.Error as exc:
        if conn is not None:
            conn.rollback()
        print(f"Error initializing database '{db_path}': {exc}")
        raise
    finally:
        if conn is not None:
            conn.close()


def execute_query(
    query: str,
    params: Sequence[Any] = (),
    db_path: str = DB_PATH,
) -> int:
    """Execute a parameterized INSERT, UPDATE, or DELETE statement."""
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = get_db_connection(db_path)
        cursor = conn.execute(query, params)
        conn.commit()
        return cursor.lastrowid
    except sqlite3.Error as exc:
        if conn is not None:
            conn.rollback()
        raise sqlite3.Error(f"Database write error: {exc}") from exc
    finally:
        if conn is not None:
            conn.close()


def fetch_all(
    query: str,
    params: Sequence[Any] = (),
    db_path: str = DB_PATH,
) -> list[sqlite3.Row]:
    """Execute a parameterized SELECT query and return all matching rows."""
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = get_db_connection(db_path)
        cursor = conn.execute(query, params)
        return cursor.fetchall()
    except sqlite3.Error as exc:
        raise sqlite3.Error(f"Database query error: {exc}") from exc
    finally:
        if conn is not None:
            conn.close()


def fetch_one(
    query: str,
    params: Sequence[Any] = (),
    db_path: str = DB_PATH,
) -> Optional[sqlite3.Row]:
    """Execute a parameterized SELECT query and return a single matching row."""
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = get_db_connection(db_path)
        cursor = conn.execute(query, params)
        return cursor.fetchone()
    except sqlite3.Error as exc:
        raise sqlite3.Error(f"Database query error: {exc}") from exc
    finally:
        if conn is not None:
            conn.close()


DEMO_VEHICLES = (
    ("CF-1001", "Tata Ultra T.16", "Tata Motors", "TS09AB1234", "Heavy Truck", "Diesel", 2023, "Active", "Primary highway freight truck"),
    ("CF-1002", "Tata Prima 2825", "Tata Motors", "TS09AB1002", "Heavy Truck", "Diesel", 2024, "Active", "Long-haul cargo carrier"),
    ("CF-1003", "Ashok Leyland 1920", "Ashok Leyland", "TS09AB1003", "Heavy Truck", "Diesel", 2022, "Active", "Regional logistics fleet"),
    ("CF-1004", "Ashok Leyland Dost", "Ashok Leyland", "TS09AB1004", "Light Truck", "Diesel", 2023, "Active", "City distribution unit"),
    ("CF-1005", "Mahindra Bolero Pickup", "Mahindra", "TS09AB1005", "Light Truck", "Diesel", 2024, "Active", "Last-mile delivery pickup"),
    ("CF-1006", "Mahindra Blazo X", "Mahindra", "TS09AB1006", "Heavy Truck", "Diesel", 2022, "Active", "Interstate freight hauler"),
    ("CF-1007", "Eicher Pro 3015", "Eicher", "TS09AB1007", "Heavy Truck", "CNG", 2024, "Active", "Urban heavy cargo vehicle"),
    ("CF-1008", "Eicher Pro 2049", "Eicher", "TS09AB1008", "Light Truck", "Diesel", 2023, "Active", "Express parcel transport"),
    ("CF-1009", "BharatBenz 1617R", "BharatBenz", "TS09AB1009", "Heavy Truck", "Diesel", 2023, "Active", "Industrial route carrier"),
    ("CF-1010", "BharatBenz 2823C", "BharatBenz", "TS09AB1010", "Heavy Truck", "Diesel", 2021, "Active", "Construction tipper unit"),
    ("CF-1011", "Isuzu D-Max", "Isuzu", "TS09AB1011", "Utility Vehicle", "Diesel", 2024, "Active", "Service & field support truck"),
    ("CF-1012", "Force Traveller", "Force Motors", "TS09AB1012", "Delivery Van", "Diesel", 2023, "Active", "Depot shuttle and cargo van"),
)


def seed_demo_vehicles(db_path: str = DB_PATH) -> dict[str, int]:
    """Idempotently ensure the 12 demonstration vehicles exist in SQLite.

    Never overwrites or deletes existing vehicle records or telemetry history.
    Missing optional metadata on existing matching rows is filled safely.
    """
    init_db(db_path)
    inserted = 0
    skipped = 0
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = get_db_connection(db_path)
        cursor = conn.cursor()
        for vehicle in DEMO_VEHICLES:
            vid, model, mfg, reg, vtype, fuel, year, status, desc = vehicle
            cursor.execute(
                """
                INSERT OR IGNORE INTO vehicles (
                    vehicle_id, vehicle_model, manufacturer, registration_number,
                    vehicle_type, fuel_type, manufacturing_year, status, description
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (vid, model, mfg, reg, vtype, fuel, year, status, desc),
            )
            if cursor.rowcount > 0:
                inserted += 1
            else:
                skipped += 1
                cursor.execute(
                    """
                    UPDATE vehicles
                    SET manufacturer = COALESCE(NULLIF(TRIM(manufacturer), ''), ?),
                        vehicle_type = COALESCE(NULLIF(TRIM(vehicle_type), ''), ?),
                        fuel_type = COALESCE(NULLIF(TRIM(fuel_type), ''), ?),
                        manufacturing_year = COALESCE(manufacturing_year, ?),
                        description = COALESCE(NULLIF(TRIM(description), ''), ?)
                    WHERE vehicle_id = ?
                    """,
                    (mfg, vtype, fuel, year, desc, vid),
                )
        conn.commit()
        return {"inserted": inserted, "skipped": skipped, "total_demo": len(DEMO_VEHICLES)}
    except sqlite3.Error as exc:
        if conn is not None:
            conn.rollback()
        raise sqlite3.Error(f"Error seeding demo vehicles: {exc}") from exc
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Initialize fleet database.")
    parser.add_argument(
        "--seed-vehicles",
        action="store_true",
        help="Idempotently add the 12 demonstration vehicles to SQLite.",
    )
    args = parser.parse_args()
    init_db()
    if args.seed_vehicles:
        result = seed_demo_vehicles()
        print(f"Demo vehicles synced: {result}")
