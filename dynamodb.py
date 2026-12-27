"""Amazon DynamoDB database layer for Connected Fleet Telemetry (AWS EC2 deployment).

Designed to coexist with the existing SQLite ``database.py`` module without
modifying or replacing local SQLite functionality.

Authentication:
    Uses the standard boto3 credential provider chain. On Amazon EC2, attach an
    IAM instance role with DynamoDB permissions; boto3 discovers temporary role
    credentials automatically from EC2 Instance Metadata Service (IMDSv2).
    Never hardcode AWS access keys or secret keys in this file.

Table Key Schemas (all four tables share partition key ``vehicle_id``):
    - ``FleetVehicles``    : PK ``vehicle_id`` (S)
    - ``VehicleTelemetry`` : PK ``vehicle_id`` (S) [optional SK ``timestamp`` (S)]
    - ``VehicleHealth``    : PK ``vehicle_id`` (S) [optional SK ``timestamp`` (S)]
    - ``VehicleAlerts``    : PK ``vehicle_id`` (S) [optional SK ``timestamp`` or ``alert_id`` (S)]

Important:
    Because live AWS DynamoDB cannot be queried from an offline local environment,
    use ``describe_existing_table_schemas()`` on EC2 to confirm the actual key
    schemas of your deployed tables before writing production data.
"""

from __future__ import annotations

import logging
import math
import os
import uuid
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import app_aws

try:
    import boto3
    from boto3.dynamodb.conditions import Attr, Key
    from botocore.config import Config as BotoConfig
    from botocore.exceptions import (
        BotoCoreError,
        ClientError,
        ConnectionClosedError,
        EndpointConnectionError,
        NoCredentialsError,
        PartialCredentialsError,
    )
except ImportError:  # pragma: no cover - keeps local SQLite deployment working without boto3
    boto3 = None
    Attr = None
    Key = None
    BotoConfig = None
    BotoCoreError = Exception
    ClientError = Exception
    ConnectionClosedError = Exception
    EndpointConnectionError = Exception
    NoCredentialsError = Exception
    PartialCredentialsError = Exception

logger = logging.getLogger(__name__)

# Reuse table names defined in app_aws.py to avoid duplicating configuration.
TABLE_VEHICLES = app_aws.TABLE_VEHICLES
TABLE_TELEMETRY = app_aws.TABLE_TELEMETRY
TABLE_HEALTH = app_aws.TABLE_HEALTH
TABLE_ALERTS = app_aws.TABLE_ALERTS
TABLE_USERS = os.environ.get("DYNAMODB_USERS_TABLE", "FleetUsers").strip() or "FleetUsers"
ALL_TABLES = (TABLE_VEHICLES, TABLE_TELEMETRY, TABLE_HEALTH, TABLE_ALERTS)
ALL_SYNC_TABLES = (*ALL_TABLES, TABLE_USERS)

DEFAULT_REGION = "us-east-1"
DEFAULT_CONNECT_TIMEOUT = 5
DEFAULT_READ_TIMEOUT = 15
DEFAULT_MAX_ATTEMPTS = 3


class DynamoDBError(RuntimeError):
    """Raised when a DynamoDB operation fails or AWS configuration is invalid."""


# ---------------------------------------------------------------------------
# Internal Conversion & Validation Helpers
# ---------------------------------------------------------------------------


def _get_region(region_name: str | None = None) -> str:
    """Resolve AWS region from argument, environment, or default."""
    if region_name and region_name.strip():
        return region_name.strip()
    return (
        os.environ.get("AWS_REGION", "").strip()
        or os.environ.get("AWS_DEFAULT_REGION", "").strip()
        or DEFAULT_REGION
    )


def _utc_iso() -> str:
    """Return current UTC time in sortable ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_timestamp(raw_value: object | None) -> str:
    """Normalize SQLite/ISO timestamp strings into sortable UTC ISO-8601 strings."""
    if raw_value is None:
        return _utc_iso()
    text = str(raw_value).strip()
    if not text:
        return _utc_iso()
    # Convert SQLite "YYYY-MM-DD HH:MM:SS" into "YYYY-MM-DDTHH:MM:SSZ"
    if " " in text and "T" not in text:
        text = text.replace(" ", "T", 1)
        if not text.endswith("Z") and "+" not in text[10:]:
            text += "Z"
    return text


def _clean_required_str(value: object, field_name: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        raise ValueError(f"{field_name} is required.")
    return cleaned


def _to_dynamo_value(value: Any) -> Any:
    """Recursively convert Python floats into Decimal for DynamoDB compatibility.

    Non-finite floats (NaN/Infinity) are rejected because DynamoDB does not
    support them.
    """
    if value is None or isinstance(value, (bool, str, bytes, Decimal)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float value is not supported by DynamoDB: {value!r}")
        try:
            return Decimal(str(round(value, 6)))
        except InvalidOperation as exc:
            raise ValueError(f"Could not convert float to Decimal: {value!r}") from exc
    if isinstance(value, dict):
        return {str(k): _to_dynamo_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_dynamo_value(item) for item in value]
    return str(value)


def _from_dynamo_value(value: Any) -> Any:
    """Recursively convert Decimal values back to int/float for Flask JSON output."""
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, dict):
        return {k: _from_dynamo_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_from_dynamo_value(item) for item in value]
    return value


def _extract_error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error") or {}
        code = error.get("Code")
        if isinstance(code, str) and code:
            return code
    return exc.__class__.__name__


def _extract_error_message(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error") or {}
        message = error.get("Message")
        if isinstance(message, str) and message:
            return message
    return str(exc)


def _require_boto3() -> None:
    if boto3 is None:
        raise DynamoDBError(
            "boto3 is not installed. Run 'pip install boto3' to enable DynamoDB operations."
        )


def _handle_boto_error(action: str, exc: Exception) -> DynamoDBError:
    code = _extract_error_code(exc)
    detail = _extract_error_message(exc)
    message = f"DynamoDB error while {action} [{code}]: {detail}"
    logger.error(message)
    return DynamoDBError(message)


# ---------------------------------------------------------------------------
# 1. Connection & Schema Inspection / Creation
# ---------------------------------------------------------------------------


def connect_dynamodb(
    region_name: str | None = None,
    endpoint_url: str | None = None,
):
    """Create and return a boto3 DynamoDB resource using the EC2 IAM role chain.

    Does NOT accept or hardcode AWS access keys or secret keys. On EC2, boto3
    automatically uses the instance's attached IAM role (IMDSv2). An optional
    ``endpoint_url`` allows targeting DynamoDB Local during testing.
    """
    _require_boto3()
    region = _get_region(region_name)
    resolved_endpoint = (
        endpoint_url.strip()
        if isinstance(endpoint_url, str) and endpoint_url.strip()
        else os.environ.get("DYNAMODB_ENDPOINT_URL", "").strip() or None
    )

    try:
        client_config = BotoConfig(
            region_name=region,
            connect_timeout=DEFAULT_CONNECT_TIMEOUT,
            read_timeout=DEFAULT_READ_TIMEOUT,
            retries={"max_attempts": DEFAULT_MAX_ATTEMPTS, "mode": "standard"},
        )
        kwargs: dict[str, Any] = {"region_name": region, "config": client_config}
        if resolved_endpoint:
            kwargs["endpoint_url"] = resolved_endpoint
        return boto3.resource("dynamodb", **kwargs)
    except (
        NoCredentialsError,
        PartialCredentialsError,
        EndpointConnectionError,
        ConnectionClosedError,
        BotoCoreError,
        ClientError,
    ) as exc:
        raise _handle_boto_error("connecting to DynamoDB", exc) from exc


def _get_table(table_name: str, ddb=None):
    resource = ddb if ddb is not None else connect_dynamodb()
    return resource.Table(table_name)


def check_connection(ddb=None) -> dict[str, Any]:
    """Verify DynamoDB connectivity and report which expected tables exist."""
    try:
        resource = ddb if ddb is not None else connect_dynamodb()
        client = resource.meta.client
        available_tables = set(client.list_tables().get("TableNames", []))
        present = [name for name in ALL_TABLES if name in available_tables]
        missing = [name for name in ALL_TABLES if name not in available_tables]
        return {
            "connected": True,
            "region": _get_region(),
            "tables_present": present,
            "tables_missing": missing,
            "users_table": TABLE_USERS,
            "users_table_present": TABLE_USERS in available_tables,
        }
    except (DynamoDBError, BotoCoreError, ClientError) as exc:
        code = _extract_error_code(exc)
        return {
            "connected": False,
            "region": _get_region(),
            "error_code": code,
            "error": _extract_error_message(exc),
        }


def describe_existing_table_schemas(ddb=None) -> dict[str, dict[str, Any]]:
    """Inspect live DynamoDB key schemas without modifying any table.

    Run this on your EC2 instance to verify that deployed tables match the
    expected partition/sort keys defined in ``app_aws.get_table_definitions()``.
    """
    resource = ddb if ddb is not None else connect_dynamodb()
    client = resource.meta.client
    schemas: dict[str, dict[str, Any]] = {}

    for table_name in ALL_TABLES:
        try:
            desc = client.describe_table(TableName=table_name)["Table"]
            schemas[table_name] = {
                "exists": True,
                "status": desc.get("TableStatus"),
                "key_schema": desc.get("KeySchema", []),
                "attribute_definitions": desc.get("AttributeDefinitions", []),
                "global_secondary_indexes": [
                    {
                        "index_name": gsi.get("IndexName"),
                        "key_schema": gsi.get("KeySchema", []),
                    }
                    for gsi in desc.get("GlobalSecondaryIndexes", [])
                ],
                "billing_mode": (desc.get("BillingModeSummary") or {}).get("BillingMode"),
            }
        except ClientError as exc:
            code = _extract_error_code(exc)
            if code == "ResourceNotFoundException":
                schemas[table_name] = {"exists": False, "error": "Table does not exist."}
            elif code in ("AccessDeniedException", "AccessDenied"):
                schemas[table_name] = {
                    "exists": None,
                    "error": "Permission denied for dynamodb:DescribeTable.",
                }
            else:
                raise _handle_boto_error(f"describing table '{table_name}'", exc) from exc
        except BotoCoreError as exc:
            raise _handle_boto_error(f"describing table '{table_name}'", exc) from exc

    return schemas


def create_tables_if_missing(wait_until_active: bool = True, ddb=None) -> dict[str, Any]:
    """Create any missing tables using the canonical schemas from ``app_aws.py``.

    Safe to call when IAM role lacks ``dynamodb:CreateTable`` or
    ``dynamodb:ListTables``: returns a clear ``permission_denied`` report
    instead of crashing or altering existing tables.
    """
    resource = ddb if ddb is not None else connect_dynamodb()
    client = resource.meta.client
    definitions = app_aws.get_table_definitions()

    try:
        existing_tables = set(client.list_tables().get("TableNames", []))
    except ClientError as exc:
        code = _extract_error_code(exc)
        if code in ("AccessDeniedException", "AccessDenied"):
            logger.warning("Skipping table creation: missing dynamodb:ListTables permission.")
            return {
                "created": [],
                "skipped": [],
                "permission_denied": True,
                "message": "IAM role lacks permission to list DynamoDB tables.",
            }
        raise _handle_boto_error("listing tables", exc) from exc
    except BotoCoreError as exc:
        raise _handle_boto_error("listing tables", exc) from exc

    created: list[str] = []
    skipped: list[str] = []
    denied: list[str] = []

    for table_def in definitions:
        name = table_def["TableName"]
        if name in existing_tables:
            skipped.append(name)
            continue
        try:
            client.create_table(**table_def)
            if wait_until_active:
                waiter = client.get_waiter("table_exists")
                waiter.wait(TableName=name, WaiterConfig={"Delay": 2, "MaxAttempts": 30})
            created.append(name)
            logger.info("Created DynamoDB table '%s'.", name)
        except ClientError as exc:
            code = _extract_error_code(exc)
            if code == "ResourceInUseException":
                skipped.append(name)
            elif code in ("AccessDeniedException", "AccessDenied"):
                denied.append(name)
                logger.warning("Permission denied while creating table '%s'.", name)
            else:
                raise _handle_boto_error(f"creating table '{name}'", exc) from exc
        except BotoCoreError as exc:
            raise _handle_boto_error(f"creating table '{name}'", exc) from exc

    return {
        "created": created,
        "skipped": skipped,
        "permission_denied": bool(denied),
        "denied_tables": denied,
    }


# ---------------------------------------------------------------------------
# 2. Item Builders (aligned with database.py & app_aws.py field names)
# ---------------------------------------------------------------------------


def _build_vehicle_item(vehicle: dict[str, Any]) -> dict[str, Any]:
    vehicle_id = _clean_required_str(vehicle.get("vehicle_id"), "vehicle_id")
    vehicle_model = str(vehicle.get("vehicle_model") or vehicle.get("vehicle_name") or "").strip()
    return _to_dynamo_value(
        {
            "vehicle_id": vehicle_id,
            "vehicle_name": vehicle_model,
            "vehicle_model": vehicle_model,
            "manufacturer": str(vehicle.get("manufacturer") or "").strip(),
            "registration_number": str(vehicle.get("registration_number") or "").strip(),
            "vehicle_type": str(vehicle.get("vehicle_type") or "").strip(),
            "fuel_type": str(vehicle.get("fuel_type") or "").strip(),
            "manufacturing_year": vehicle.get("manufacturing_year"),
            "status": str(vehicle.get("status") or "Active").strip() or "Active",
            "description": str(vehicle.get("description") or "").strip(),
            "created_at": _normalize_timestamp(vehicle.get("created_at")),
            "updated_at": _utc_iso(),
        }
    )


def _build_telemetry_item(reading: dict[str, Any]) -> dict[str, Any]:
    vehicle_id = _clean_required_str(reading.get("vehicle_id"), "vehicle_id")
    timestamp = _normalize_timestamp(reading.get("recorded_at") or reading.get("timestamp"))
    return _to_dynamo_value(
        {
            "vehicle_id": vehicle_id,
            "timestamp": timestamp,
            "recorded_at": timestamp,
            "engine_temperature": reading.get("engine_temperature"),
            "engine_health": reading.get("engine_health"),
            "battery_voltage": reading.get("battery_voltage"),
            "usage_hours": reading.get("usage_hours"),
            "profile": reading.get("profile"),
        }
    )


def _build_health_item(result: dict[str, Any]) -> dict[str, Any]:
    vehicle_id = _clean_required_str(result.get("vehicle_id"), "vehicle_id")
    telemetry = result.get("telemetry") if isinstance(result.get("telemetry"), dict) else {}
    timestamp = _normalize_timestamp(
        result.get("calculated_at")
        or telemetry.get("recorded_at")
        or result.get("timestamp")
    )
    status = str(result.get("status") or result.get("risk_level") or "Unknown").strip()
    return _to_dynamo_value(
        {
            "vehicle_id": vehicle_id,
            "timestamp": timestamp,
            "health_score": result.get("health_score"),
            "health_status": status,
            "risk_level": status,
            "recommendation": str(result.get("recommendation") or ""),
            "detected_faults": result.get("faults") or result.get("detected_faults") or [],
            "component_scores": result.get("component_scores") or {},
        }
    )


def _build_alert_item(alert: dict[str, Any]) -> dict[str, Any]:
    vehicle_id = _clean_required_str(alert.get("vehicle_id"), "vehicle_id")
    alert_type = str(alert.get("alert_type") or alert.get("fault_type") or "").strip()
    timestamp = _normalize_timestamp(alert.get("created_at") or alert.get("timestamp"))
    # Deterministic alert_id prevents duplicate inserts on retries.
    alert_id = str(
        alert.get("alert_id")
        or (f"alert-{alert['id']}" if alert.get("id") is not None else "")
        or uuid.uuid5(uuid.NAMESPACE_DNS, f"{vehicle_id}:{alert_type}:{timestamp}")
    )
    return _to_dynamo_value(
        {
            "alert_id": alert_id,
            "vehicle_id": vehicle_id,
            "vehicle_model": str(alert.get("vehicle_model") or "").strip(),
            "alert_type": alert_type,
            "severity": str(alert.get("severity") or "Warning").strip(),
            "message": str(alert.get("message") or "").strip(),
            "status": str(alert.get("status") or "Open").strip(),
            "timestamp": timestamp,
            "created_at": timestamp,
        }
    )


# ---------------------------------------------------------------------------
# 3. Single-Item & Batch Write Operations
# ---------------------------------------------------------------------------


def insert_vehicle(vehicle: dict[str, Any], ddb=None) -> dict[str, Any]:
    """Insert or update one vehicle record in ``FleetVehicles``."""
    item = _build_vehicle_item(vehicle)
    try:
        table = _get_table(TABLE_VEHICLES, ddb)
        table.put_item(Item=item)
        return {"ok": True, "table": TABLE_VEHICLES, "vehicle_id": item["vehicle_id"]}
    except (BotoCoreError, ClientError) as exc:
        raise _handle_boto_error(f"inserting vehicle '{item['vehicle_id']}'", exc) from exc


def batch_insert_vehicles(vehicles: Iterable[dict[str, Any]], ddb=None) -> dict[str, Any]:
    """Insert multiple vehicle records in batches using ``batch_writer()``."""
    return _batch_put(TABLE_VEHICLES, vehicles, _build_vehicle_item, ddb=ddb)


def store_telemetry(reading: dict[str, Any], ddb=None) -> dict[str, Any]:
    """Store one live telemetry reading in ``VehicleTelemetry``."""
    item = _build_telemetry_item(reading)
    try:
        table = _get_table(TABLE_TELEMETRY, ddb)
        table.put_item(Item=item)
        return {
            "ok": True,
            "table": TABLE_TELEMETRY,
            "vehicle_id": item["vehicle_id"],
            "timestamp": item["timestamp"],
        }
    except (BotoCoreError, ClientError) as exc:
        raise _handle_boto_error(f"storing telemetry for '{item['vehicle_id']}'", exc) from exc


def batch_store_telemetry(readings: Iterable[dict[str, Any]], ddb=None) -> dict[str, Any]:
    """Store multiple telemetry readings efficiently using ``batch_writer()``."""
    return _batch_put(TABLE_TELEMETRY, readings, _build_telemetry_item, ddb=ddb)


def store_health_record(result: dict[str, Any], ddb=None) -> dict[str, Any]:
    """Store one vehicle health evaluation result in ``VehicleHealth``."""
    item = _build_health_item(result)
    try:
        table = _get_table(TABLE_HEALTH, ddb)
        table.put_item(Item=item)
        return {
            "ok": True,
            "table": TABLE_HEALTH,
            "vehicle_id": item["vehicle_id"],
            "timestamp": item["timestamp"],
        }
    except (BotoCoreError, ClientError) as exc:
        raise _handle_boto_error(f"storing health record for '{item['vehicle_id']}'", exc) from exc


def batch_store_health_records(results: Iterable[dict[str, Any]], ddb=None) -> dict[str, Any]:
    """Store multiple health evaluation records using ``batch_writer()``."""
    return _batch_put(TABLE_HEALTH, results, _build_health_item, ddb=ddb)


def store_alert(alert: dict[str, Any], ddb=None) -> dict[str, Any]:
    """Store one vehicle fault alert in ``VehicleAlerts`` (PK: ``vehicle_id``)."""
    item = _build_alert_item(alert)
    try:
        table = _get_table(TABLE_ALERTS, ddb)
        table.put_item(Item=item)
        return {
            "ok": True,
            "table": TABLE_ALERTS,
            "vehicle_id": item["vehicle_id"],
            "alert_id": item["alert_id"],
        }
    except (BotoCoreError, ClientError) as exc:
        raise _handle_boto_error(f"storing alert '{item['alert_id']}'", exc) from exc


def batch_store_alerts(alerts: Iterable[dict[str, Any]], ddb=None) -> dict[str, Any]:
    """Store multiple alerts efficiently using ``batch_writer()``."""
    return _batch_put(TABLE_ALERTS, alerts, _build_alert_item, ddb=ddb)


def _batch_put(
    table_name: str,
    records: Iterable[dict[str, Any]],
    builder,
    ddb=None,
) -> dict[str, Any]:
    """Write validated items in batches via DynamoDB ``batch_writer()``.

    Invalid individual records are collected in ``errors`` instead of aborting
    the entire batch. ``batch_writer()`` automatically chunks writes into groups
    of 25 and retries unprocessed items.
    """
    items: list[dict[str, Any]] = []
    errors: list[str] = []
    for index, record in enumerate(records):
        try:
            items.append(builder(record))
        except ValueError as exc:
            errors.append(f"Item #{index}: {exc}")

    if not items:
        return {"ok": not errors, "table": table_name, "written": 0, "errors": errors}

    try:
        table = _get_table(table_name, ddb)
        with table.batch_writer() as batch:
            for item in items:
                batch.put_item(Item=item)
        return {"ok": not errors, "table": table_name, "written": len(items), "errors": errors}
    except (BotoCoreError, ClientError) as exc:
        raise _handle_boto_error(f"batch writing to '{table_name}'", exc) from exc


# ---------------------------------------------------------------------------
# 4. Read / Query Operations (with pagination & Decimal conversion)
# ---------------------------------------------------------------------------


def get_vehicle(vehicle_id: str, ddb=None) -> dict[str, Any] | None:
    """Retrieve one vehicle record from ``FleetVehicles`` by partition key."""
    cleaned_id = _clean_required_str(vehicle_id, "vehicle_id")
    try:
        table = _get_table(TABLE_VEHICLES, ddb)
        response = table.get_item(Key={"vehicle_id": cleaned_id})
        item = response.get("Item")
        return _from_dynamo_value(item) if item else None
    except (BotoCoreError, ClientError) as exc:
        raise _handle_boto_error(f"retrieving vehicle '{cleaned_id}'", exc) from exc


def get_all_vehicles(status: str | None = None, ddb=None) -> list[dict[str, Any]]:
    """Retrieve all vehicles from ``FleetVehicles`` (optionally filtered by status)."""
    filter_expr = None
    if status and status.strip():
        _require_boto3()
        filter_expr = Attr("status").eq(status.strip())
    items = _paginated_scan(TABLE_VEHICLES, filter_expression=filter_expr, ddb=ddb)
    items.sort(key=lambda item: str(item.get("vehicle_id", "")))
    return items


def get_telemetry_history(
    vehicle_id: str,
    limit: int = 20,
    newest_first: bool = True,
    start_timestamp: str | None = None,
    end_timestamp: str | None = None,
    ddb=None,
) -> list[dict[str, Any]]:
    """Query telemetry history for a vehicle from ``VehicleTelemetry``."""
    return _query_by_vehicle_timestamp(
        TABLE_TELEMETRY,
        vehicle_id=vehicle_id,
        limit=limit,
        newest_first=newest_first,
        start_timestamp=start_timestamp,
        end_timestamp=end_timestamp,
        ddb=ddb,
    )


def get_health_records(
    vehicle_id: str,
    limit: int = 20,
    newest_first: bool = True,
    start_timestamp: str | None = None,
    end_timestamp: str | None = None,
    ddb=None,
) -> list[dict[str, Any]]:
    """Query health evaluation records for a vehicle from ``VehicleHealth``."""
    return _query_by_vehicle_timestamp(
        TABLE_HEALTH,
        vehicle_id=vehicle_id,
        limit=limit,
        newest_first=newest_first,
        start_timestamp=start_timestamp,
        end_timestamp=end_timestamp,
        ddb=ddb,
    )


def get_alerts(
    vehicle_id: str | None = None,
    status: str | None = None,
    severity: str | None = None,
    limit: int | None = None,
    ddb=None,
) -> list[dict[str, Any]]:
    """Retrieve alerts from ``VehicleAlerts`` (PK: ``vehicle_id``).

    When ``vehicle_id`` is provided, performs an efficient partition-key
    ``query()`` directly on ``vehicle_id``. When omitted, performs a paginated
    ``scan()`` across all vehicles.
    """
    _require_boto3()
    if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 1):
        raise ValueError("limit must be a positive integer.")

    filter_expr = None

    def _add_filter(condition) -> None:
        nonlocal filter_expr
        filter_expr = condition if filter_expr is None else filter_expr & condition

    if status is not None and str(status).strip():
        _add_filter(Attr("status").eq(str(status).strip()))
    if severity is not None and str(severity).strip():
        _add_filter(Attr("severity").eq(str(severity).strip()))

    cleaned_id = str(vehicle_id).strip() if vehicle_id is not None else ""
    if cleaned_id:
        query_kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("vehicle_id").eq(cleaned_id),
        }
        if filter_expr is not None:
            query_kwargs["FilterExpression"] = filter_expr

        items: list[dict[str, Any]] = []
        try:
            table = _get_table(TABLE_ALERTS, ddb)
            while True:
                response = table.query(**query_kwargs)
                items.extend(_from_dynamo_value(row) for row in response.get("Items", []))
                last_key = response.get("LastEvaluatedKey")
                if not last_key:
                    break
                query_kwargs["ExclusiveStartKey"] = last_key
        except (BotoCoreError, ClientError) as exc:
            raise _handle_boto_error(f"querying alerts for '{cleaned_id}'", exc) from exc
    else:
        items = _paginated_scan(TABLE_ALERTS, filter_expression=filter_expr, ddb=ddb)

    items.sort(key=lambda item: str(item.get("timestamp") or item.get("created_at") or ""), reverse=True)
    return items[:limit] if limit is not None else items


def _query_by_vehicle_timestamp(
    table_name: str,
    vehicle_id: str,
    limit: int = 20,
    newest_first: bool = True,
    start_timestamp: str | None = None,
    end_timestamp: str | None = None,
    ddb=None,
) -> list[dict[str, Any]]:
    _require_boto3()
    cleaned_id = _clean_required_str(vehicle_id, "vehicle_id")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer.")

    key_expr = Key("vehicle_id").eq(cleaned_id)
    if start_timestamp and end_timestamp:
        key_expr = key_expr & Key("timestamp").between(
            _normalize_timestamp(start_timestamp),
            _normalize_timestamp(end_timestamp),
        )
    elif start_timestamp:
        key_expr = key_expr & Key("timestamp").gte(_normalize_timestamp(start_timestamp))
    elif end_timestamp:
        key_expr = key_expr & Key("timestamp").lte(_normalize_timestamp(end_timestamp))

    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": key_expr,
        "ScanIndexForward": not newest_first,
        "Limit": limit,
    }

    try:
        table = _get_table(table_name, ddb)
        while len(items) < limit:
            remaining = limit - len(items)
            query_kwargs["Limit"] = remaining
            response = table.query(**query_kwargs)
            items.extend(_from_dynamo_value(row) for row in response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            query_kwargs["ExclusiveStartKey"] = last_key
        return items[:limit]
    except (BotoCoreError, ClientError) as exc:
        raise _handle_boto_error(f"querying '{table_name}' for '{cleaned_id}'", exc) from exc


def _paginated_scan(
    table_name: str,
    filter_expression=None,
    ddb=None,
) -> list[dict[str, Any]]:
    scan_kwargs: dict[str, Any] = {}
    if filter_expression is not None:
        scan_kwargs["FilterExpression"] = filter_expression

    items: list[dict[str, Any]] = []
    try:
        table = _get_table(table_name, ddb)
        while True:
            response = table.scan(**scan_kwargs)
            items.extend(_from_dynamo_value(row) for row in response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            scan_kwargs["ExclusiveStartKey"] = last_key
        return items
    except (BotoCoreError, ClientError) as exc:
        raise _handle_boto_error(f"scanning '{table_name}'", exc) from exc


def _build_user_item(
    user: dict[str, Any],
    record_login: bool = False,
) -> dict[str, Any]:
    raw_id = user.get("user_id") if user.get("user_id") is not None else user.get("id")
    user_id = _clean_required_str(raw_id, "user_id")
    email = str(user.get("email") or "").strip().lower()
    username = str(user.get("username") or (email.split("@", 1)[0] if "@" in email else email)).strip()
    now_iso = _utc_iso()
    item: dict[str, Any] = {
        "user_id": user_id,
        "full_name": str(user.get("full_name") or "").strip(),
        "email": email,
        "username": username,
        "role": str(user.get("role") or "driver").strip().lower(),
        "assigned_vehicle_id": str(user["assigned_vehicle_id"]).strip()
        if user.get("assigned_vehicle_id")
        else None,
        "profile_photo": str(user["profile_photo"]).strip()
        if user.get("profile_photo")
        else None,
        "is_active": bool(user.get("is_active", True)),
        "created_at": _normalize_timestamp(user.get("created_at")),
        "updated_at": now_iso,
    }
    # Store hashed password only (never plaintext) so DynamoDB mirrors SQLite users.
    if user.get("password_hash"):
        item["password_hash"] = str(user["password_hash"])
    if record_login:
        item["last_login_at"] = now_iso
    elif user.get("last_login_at"):
        item["last_login_at"] = _normalize_timestamp(user["last_login_at"])
    return _to_dynamo_value(item)


def get_users_table_definition() -> dict[str, Any]:
    """Return the CreateTable definition for the DynamoDB users/logins table."""
    return {
        "TableName": TABLE_USERS,
        "KeySchema": [{"AttributeName": "user_id", "KeyType": "HASH"}],
        "AttributeDefinitions": [{"AttributeName": "user_id", "AttributeType": "S"}],
        "BillingMode": "PAY_PER_REQUEST",
    }


def create_users_table_if_missing(wait_until_active: bool = True, ddb=None) -> dict[str, Any]:
    """Create the ``FleetUsers`` table (PK: ``user_id``) if it does not already exist."""
    resource = ddb if ddb is not None else connect_dynamodb()
    client = resource.meta.client
    table_def = get_users_table_definition()
    name = table_def["TableName"]
    try:
        existing_tables = set(client.list_tables().get("TableNames", []))
        if name in existing_tables:
            return {"created": False, "skipped": True, "table": name}
        client.create_table(**table_def)
        if wait_until_active:
            waiter = client.get_waiter("table_exists")
            waiter.wait(TableName=name, WaiterConfig={"Delay": 2, "MaxAttempts": 30})
        return {"created": True, "skipped": False, "table": name}
    except ClientError as exc:
        code = _extract_error_code(exc)
        if code == "ResourceInUseException":
            return {"created": False, "skipped": True, "table": name}
        if code in ("AccessDeniedException", "AccessDenied"):
            return {
                "created": False,
                "permission_denied": True,
                "table": name,
                "message": "IAM role lacks permission to create the users table.",
            }
        raise _handle_boto_error(f"creating table '{name}'", exc) from exc
    except BotoCoreError as exc:
        raise _handle_boto_error(f"creating table '{name}'", exc) from exc


def store_user(
    user: dict[str, Any],
    record_login: bool = False,
    ddb=None,
) -> dict[str, Any]:
    """Insert or update a user record (and optional login timestamp) in ``FleetUsers``."""
    item = _build_user_item(user, record_login=record_login)
    try:
        table = _get_table(TABLE_USERS, ddb)
        table.put_item(Item=item)
        return {
            "ok": True,
            "table": TABLE_USERS,
            "user_id": item["user_id"],
            "last_login_at": item.get("last_login_at"),
        }
    except (BotoCoreError, ClientError) as exc:
        raise _handle_boto_error(f"storing user '{item['user_id']}'", exc) from exc


def get_user(user_id: str | int, ddb=None) -> dict[str, Any] | None:
    """Retrieve one user record from ``FleetUsers`` by partition key ``user_id``."""
    cleaned_id = _clean_required_str(user_id, "user_id")
    try:
        table = _get_table(TABLE_USERS, ddb)
        response = table.get_item(Key={"user_id": cleaned_id})
        item = response.get("Item")
        return _from_dynamo_value(item) if item else None
    except (BotoCoreError, ClientError) as exc:
        raise _handle_boto_error(f"retrieving user '{cleaned_id}'", exc) from exc


def get_all_users(ddb=None) -> list[dict[str, Any]]:
    """Retrieve all stored users from ``FleetUsers`` (paginated scan)."""
    items = _paginated_scan(TABLE_USERS, ddb=ddb)
    items.sort(key=lambda item: str(item.get("user_id", "")))
    return items


# ---------------------------------------------------------------------------
# Safe Dual-Write Sync Helpers (no-op unless AWS_MODE=aws; never break SQLite)
# ---------------------------------------------------------------------------


def is_enabled() -> bool:
    """Return True when AWS_MODE=aws enables live DynamoDB mirroring."""
    return app_aws.is_aws_mode_enabled()


def sync_telemetry_safe(reading: dict[str, Any], ddb=None) -> dict[str, Any]:
    """Mirror one telemetry reading to DynamoDB when AWS_MODE=aws."""
    if not is_enabled():
        return {"synced": False, "reason": "LOCAL MODE active."}
    try:
        return {"synced": True, **store_telemetry(reading, ddb=ddb)}
    except Exception as exc:
        logger.warning("DynamoDB telemetry sync skipped: %s", exc)
        return {"synced": False, "error": str(exc)}


def sync_health_safe(result: dict[str, Any], ddb=None) -> dict[str, Any]:
    """Mirror one health score result to DynamoDB when AWS_MODE=aws."""
    if not is_enabled():
        return {"synced": False, "reason": "LOCAL MODE active."}
    try:
        return {"synced": True, **store_health_record(result, ddb=ddb)}
    except Exception as exc:
        logger.warning("DynamoDB health sync skipped: %s", exc)
        return {"synced": False, "error": str(exc)}


def sync_alert_safe(alert: dict[str, Any], ddb=None) -> dict[str, Any]:
    """Mirror one alert record to DynamoDB when AWS_MODE=aws."""
    if not is_enabled():
        return {"synced": False, "reason": "LOCAL MODE active."}
    try:
        return {"synced": True, **store_alert(alert, ddb=ddb)}
    except Exception as exc:
        logger.warning("DynamoDB alert sync skipped: %s", exc)
        return {"synced": False, "error": str(exc)}


def sync_user_safe(
    user: dict[str, Any],
    record_login: bool = False,
    ddb=None,
) -> dict[str, Any]:
    """Mirror one user account / login event to DynamoDB when AWS_MODE=aws."""
    if not is_enabled():
        return {"synced": False, "reason": "LOCAL MODE active."}
    try:
        return {"synced": True, **store_user(user, record_login=record_login, ddb=ddb)}
    except Exception as exc:
        logger.warning("DynamoDB user sync skipped: %s", exc)
        return {"synced": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# 5. Live Simulator Stream Integration Helper
# ---------------------------------------------------------------------------


def store_live_telemetry_stream(
    readings_stream: Iterator[dict[str, Any]],
    batch_size: int = 12,
    max_readings: int | None = None,
    ddb=None,
) -> dict[str, Any]:
    """Continuously persist readings from a Python generator (e.g. ``simulator.py``).

    Buffers readings up to ``batch_size`` (capped at 25 for DynamoDB batch limits)
    and flushes them via ``batch_store_telemetry()``. Handles ``KeyboardInterrupt``
    gracefully by flushing any buffered readings before returning.
    """
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer.")
    effective_batch_size = min(batch_size, 25)

    buffer: list[dict[str, Any]] = []
    total_written = 0
    all_errors: list[str] = []
    processed = 0

    def _flush() -> None:
        nonlocal total_written
        if not buffer:
            return
        try:
            outcome = batch_store_telemetry(buffer, ddb=ddb)
            total_written += outcome["written"]
            all_errors.extend(outcome["errors"])
        except DynamoDBError as exc:
            all_errors.append(str(exc))
            logger.error("Failed to flush telemetry batch to DynamoDB: %s", exc)
        finally:
            buffer.clear()

    try:
        for reading in readings_stream:
            buffer.append(reading)
            processed += 1
            if len(buffer) >= effective_batch_size:
                _flush()
            if max_readings is not None and processed >= max_readings:
                break
    except KeyboardInterrupt:
        logger.info("Live DynamoDB telemetry stream interrupted; flushing buffer.")
    finally:
        _flush()

    return {
        "processed": processed,
        "written": total_written,
        "errors": all_errors,
    }


if __name__ == "__main__":
    import argparse
    import json

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Connected Fleet DynamoDB helper CLI.")
    parser.add_argument("--check", action="store_true", help="Verify EC2/IAM connectivity and table presence.")
    parser.add_argument("--describe", action="store_true", help="Inspect live key schemas of all four tables.")
    parser.add_argument("--create-tables", action="store_true", help="Create missing vehicle tables if IAM permits.")
    parser.add_argument("--create-users-table", action="store_true", help="Create FleetUsers table for user/login sync if IAM permits.")
    args = parser.parse_args()

    try:
        if args.describe:
            print(json.dumps(describe_existing_table_schemas(), indent=2))
        elif args.create_tables:
            print(json.dumps(create_tables_if_missing(), indent=2))
        elif args.create_users_table:
            print(json.dumps(create_users_table_if_missing(), indent=2))
        else:
            print(json.dumps(check_connection(), indent=2))
    except DynamoDBError as exc:
        print(f"Error: {exc}")
        raise SystemExit(1) from exc
