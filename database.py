"""SQLite database configuration and initialization for Connected Fleet Platform."""

import os
import sqlite3
from typing import Any, Optional, Sequence

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "fleet.db")


def get_db_connection(db_path: str = DB_PATH) -> sqlite3.Connection:
    """Create and return a SQLite connection with foreign keys enabled."""
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn
    except sqlite3.Error as exc:
        raise sqlite3.Error(f"Failed to connect to database '{db_path}': {exc}") from exc


def init_db(db_path: str = DB_PATH) -> None:
    """Initialize the fleet database and create all required tables."""
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = get_db_connection(db_path)
        cursor = conn.cursor()

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS vehicles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vehicle_id TEXT UNIQUE NOT NULL,
                vehicle_model TEXT NOT NULL,
                registration_number TEXT,
                status TEXT DEFAULT 'Active',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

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


if __name__ == "__main__":
    init_db()
