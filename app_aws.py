"""AWS cloud integration layer for Connected Fleet Telemetry.

Supports optional integration with:
- Amazon DynamoDB (FleetVehicles, VehicleTelemetry, VehicleHealth, VehicleAlerts)
- Amazon SNS (critical fault notifications)
- AWS IoT Core (telemetry MQTT topic publishing)
- Amazon CloudWatch (fleet metrics)
- AWS Lambda-ready reusable handler functions

LOCAL MODE works with zero AWS credentials and even without boto3 installed.
AWS resources are never created automatically during application startup.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

try:
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError:  # pragma: no cover - allows LOCAL MODE without boto3 installed
    boto3 = None
    BotoCoreError = Exception
    ClientError = Exception

# DynamoDB table names
TABLE_VEHICLES = "FleetVehicles"
TABLE_TELEMETRY = "VehicleTelemetry"
TABLE_HEALTH = "VehicleHealth"
TABLE_ALERTS = "VehicleAlerts"

CLOUDWATCH_NAMESPACE = os.environ.get("CLOUDWATCH_NAMESPACE", "ConnectedFleetTelemetry")


def get_aws_config() -> dict:
    """Return non-secret AWS configuration details for status checks and UI."""
    aws_mode_raw = os.environ.get("AWS_MODE", "local").strip().lower()
    region = os.environ.get("AWS_REGION", "us-east-1").strip() or "us-east-1"
    iot_endpoint = os.environ.get("AWS_IOT_ENDPOINT", "").strip()
    sns_topic_arn = os.environ.get("AWS_SNS_TOPIC_ARN", "").strip()
    has_credentials = bool(
        os.environ.get("AWS_ACCESS_KEY_ID") and os.environ.get("AWS_SECRET_ACCESS_KEY")
    )

    return {
        "mode": "aws" if aws_mode_raw in ("aws", "true", "1", "enabled") else "local",
        "aws_mode_enabled": aws_mode_raw in ("aws", "true", "1", "enabled"),
        "region": region,
        "boto3_installed": boto3 is not None,
        "credentials_env_configured": has_credentials,
        "iot_configured": bool(iot_endpoint),
        "sns_configured": bool(sns_topic_arn),
        "cloudwatch_namespace": CLOUDWATCH_NAMESPACE,
        "tables": [TABLE_VEHICLES, TABLE_TELEMETRY, TABLE_HEALTH, TABLE_ALERTS],
    }


def is_aws_mode_enabled() -> bool:
    """Return True when AWS_MODE enables cloud synchronization."""
    return get_aws_config()["aws_mode_enabled"]


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _to_dynamo_value(value: Any) -> Any:
    """Recursively convert floats to Decimal because DynamoDB rejects raw floats."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return Decimal(str(round(value, 4)))
    if isinstance(value, int):
        return value
    if isinstance(value, dict):
        return {str(k): _to_dynamo_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_dynamo_value(item) for item in value]
    return value


def _get_region() -> str:
    return os.environ.get("AWS_REGION", "us-east-1").strip() or "us-east-1"


def _require_boto3() -> None:
    if boto3 is None:
        raise RuntimeError(
            "boto3 is not installed. Run 'pip install boto3' to enable AWS integration."
        )


def _dynamodb_resource():
    _require_boto3()
    return boto3.resource("dynamodb", region_name=_get_region())


def _sns_client():
    _require_boto3()
    return boto3.client("sns", region_name=_get_region())


def _iot_data_client():
    _require_boto3()
    endpoint = os.environ.get("AWS_IOT_ENDPOINT", "").strip()
    if not endpoint:
        raise ValueError("AWS_IOT_ENDPOINT is not configured.")
    endpoint_url = endpoint if endpoint.startswith("https://") else f"https://{endpoint}"
    return boto3.client("iot-data", region_name=_get_region(), endpoint_url=endpoint_url)


def _cloudwatch_client():
    _require_boto3()
    return boto3.client("cloudwatch", region_name=_get_region())


# ---------------------------------------------------------------------------
# Explicit DynamoDB Setup (NEVER called automatically on startup)
# ---------------------------------------------------------------------------


def get_table_definitions() -> list[dict]:
    """Return the CreateTable definitions for all four DynamoDB tables."""
    return [
        {
            "TableName": TABLE_VEHICLES,
            "KeySchema": [{"AttributeName": "vehicle_id", "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": "vehicle_id", "AttributeType": "S"}],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": TABLE_TELEMETRY,
            "KeySchema": [
                {"AttributeName": "vehicle_id", "KeyType": "HASH"},
                {"AttributeName": "timestamp", "KeyType": "RANGE"},
            ],
            "AttributeDefinitions": [
                {"AttributeName": "vehicle_id", "AttributeType": "S"},
                {"AttributeName": "timestamp", "AttributeType": "S"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": TABLE_HEALTH,
            "KeySchema": [
                {"AttributeName": "vehicle_id", "KeyType": "HASH"},
                {"AttributeName": "timestamp", "KeyType": "RANGE"},
            ],
            "AttributeDefinitions": [
                {"AttributeName": "vehicle_id", "AttributeType": "S"},
                {"AttributeName": "timestamp", "AttributeType": "S"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": TABLE_ALERTS,
            "KeySchema": [{"AttributeName": "vehicle_id", "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": "vehicle_id", "AttributeType": "S"}],
            "BillingMode": "PAY_PER_REQUEST",
        },
    ]


def create_dynamodb_tables(dry_run: bool = False) -> dict:
    """Explicitly create the DynamoDB tables (only when run manually by user)."""
    definitions = get_table_definitions()
    if dry_run:
        return {"created": [], "dry_run": True, "tables": [d["TableName"] for d in definitions]}

    ddb = _dynamodb_resource()
    client = ddb.meta.client
    existing = set(client.list_tables().get("TableNames", []))
    created: list[str] = []
    skipped: list[str] = []

    for table_def in definitions:
        name = table_def["TableName"]
        if name in existing:
            skipped.append(name)
            continue
        client.create_table(**table_def)
        created.append(name)

    return {"created": created, "skipped": skipped, "dry_run": False}


# ---------------------------------------------------------------------------
# A. Amazon DynamoDB Operations
# ---------------------------------------------------------------------------


def put_vehicle(vehicle: dict) -> dict:
    """Store or update a vehicle record in the FleetVehicles DynamoDB table."""
    vehicle_id = str(vehicle.get("vehicle_id", "")).strip()
    if not vehicle_id:
        raise ValueError("vehicle_id is required.")

    item = _to_dynamo_value(
        {
            "vehicle_id": vehicle_id,
            "vehicle_name": vehicle.get("vehicle_model") or vehicle.get("vehicle_name") or "",
            "manufacturer": vehicle.get("manufacturer") or "",
            "registration_number": vehicle.get("registration_number") or "",
            "vehicle_type": vehicle.get("vehicle_type") or "",
            "status": vehicle.get("status") or "Active",
        }
    )
    table = _dynamodb_resource().Table(TABLE_VEHICLES)
    table.put_item(Item=item)
    return {"ok": True, "table": TABLE_VEHICLES, "vehicle_id": vehicle_id}


def get_vehicle(vehicle_id: str) -> dict | None:
    """Retrieve one vehicle record from FleetVehicles."""
    table = _dynamodb_resource().Table(TABLE_VEHICLES)
    response = table.get_item(Key={"vehicle_id": str(vehicle_id).strip()})
    return response.get("Item")


def put_telemetry(reading: dict) -> dict:
    """Store one sensor reading in VehicleTelemetry."""
    vehicle_id = str(reading.get("vehicle_id", "")).strip()
    if not vehicle_id:
        raise ValueError("vehicle_id is required.")
    timestamp = str(reading.get("recorded_at") or reading.get("timestamp") or _utc_iso())

    item = _to_dynamo_value(
        {
            "vehicle_id": vehicle_id,
            "timestamp": timestamp,
            "engine_temperature": reading.get("engine_temperature"),
            "engine_health": reading.get("engine_health"),
            "battery_voltage": reading.get("battery_voltage"),
            "usage_hours": reading.get("usage_hours"),
        }
    )
    table = _dynamodb_resource().Table(TABLE_TELEMETRY)
    table.put_item(Item=item)
    return {"ok": True, "table": TABLE_TELEMETRY, "vehicle_id": vehicle_id, "timestamp": timestamp}


def get_vehicle_telemetry(vehicle_id: str, limit: int = 20) -> list[dict]:
    """Query recent telemetry records for one vehicle from VehicleTelemetry."""
    _require_boto3()
    from boto3.dynamodb.conditions import Key

    table = _dynamodb_resource().Table(TABLE_TELEMETRY)
    response = table.query(
        KeyConditionExpression=Key("vehicle_id").eq(str(vehicle_id).strip()),
        ScanIndexForward=False,
        Limit=max(int(limit), 1),
    )
    return response.get("Items", [])


def put_health_result(result: dict) -> dict:
    """Store one health evaluation result in VehicleHealth."""
    vehicle_id = str(result.get("vehicle_id", "")).strip()
    if not vehicle_id:
        raise ValueError("vehicle_id is required.")
    telemetry = result.get("telemetry") or {}
    timestamp = str(telemetry.get("recorded_at") or result.get("timestamp") or _utc_iso())

    item = _to_dynamo_value(
        {
            "vehicle_id": vehicle_id,
            "timestamp": timestamp,
            "health_score": result.get("health_score"),
            "health_status": result.get("status") or result.get("risk_level") or "Unknown",
            "detected_faults": result.get("faults") or [],
        }
    )
    table = _dynamodb_resource().Table(TABLE_HEALTH)
    table.put_item(Item=item)
    return {"ok": True, "table": TABLE_HEALTH, "vehicle_id": vehicle_id, "timestamp": timestamp}


def get_vehicle_health_history(vehicle_id: str, limit: int = 20) -> list[dict]:
    """Query recent health evaluation records for one vehicle from VehicleHealth."""
    _require_boto3()
    from boto3.dynamodb.conditions import Key

    table = _dynamodb_resource().Table(TABLE_HEALTH)
    response = table.query(
        KeyConditionExpression=Key("vehicle_id").eq(str(vehicle_id).strip()),
        ScanIndexForward=False,
        Limit=max(int(limit), 1),
    )
    return response.get("Items", [])


def put_alert(alert: dict) -> dict:
    """Store one alert in VehicleAlerts (partition key: vehicle_id)."""
    vehicle_id = str(alert.get("vehicle_id", "")).strip()
    if not vehicle_id:
        raise ValueError("vehicle_id is required.")
    alert_type = str(alert.get("alert_type", "")).strip()
    timestamp = str(alert.get("created_at") or alert.get("timestamp") or _utc_iso())
    alert_id = str(
        alert.get("alert_id")
        or (f"alert-{alert['id']}" if alert.get("id") is not None else "")
        or uuid.uuid5(uuid.NAMESPACE_DNS, f"{vehicle_id}:{alert_type}:{timestamp}")
    )

    item = _to_dynamo_value(
        {
            "vehicle_id": vehicle_id,
            "alert_id": alert_id,
            "alert_type": alert_type,
            "severity": alert.get("severity") or "Warning",
            "message": alert.get("message") or "",
            "status": alert.get("status") or "Open",
            "timestamp": timestamp,
        }
    )
    table = _dynamodb_resource().Table(TABLE_ALERTS)
    table.put_item(Item=item)
    return {"ok": True, "table": TABLE_ALERTS, "vehicle_id": vehicle_id, "alert_id": alert_id}


def get_alerts_for_vehicle(vehicle_id: str) -> list[dict]:
    """Query stored alerts for a single vehicle from VehicleAlerts by partition key."""
    _require_boto3()
    from boto3.dynamodb.conditions import Key

    cleaned_id = str(vehicle_id).strip()
    if not cleaned_id:
        raise ValueError("vehicle_id is required.")
    table = _dynamodb_resource().Table(TABLE_ALERTS)
    response = table.query(KeyConditionExpression=Key("vehicle_id").eq(cleaned_id))
    return response.get("Items", [])


# ---------------------------------------------------------------------------
# B. Amazon SNS Critical Alert Notifications
# ---------------------------------------------------------------------------


def send_critical_alert_notification(alert: dict) -> dict:
    """Publish an SNS notification only for Critical alerts when SNS is configured."""
    severity = str(alert.get("severity", "")).strip().lower()
    if severity != "critical":
        return {"sent": False, "reason": "Only Critical alerts trigger SNS notifications."}

    topic_arn = os.environ.get("AWS_SNS_TOPIC_ARN", "").strip()
    if not topic_arn:
        return {"sent": False, "reason": "AWS_SNS_TOPIC_ARN is not configured."}

    vehicle_id = str(alert.get("vehicle_id", "unknown"))
    fault_type = str(alert.get("alert_type") or alert.get("fault_type") or "fault")
    message_text = (
        f"CRITICAL FLEET ALERT\n"
        f"Vehicle ID: {vehicle_id}\n"
        f"Fault Type: {fault_type}\n"
        f"Severity: Critical\n"
        f"Details: {alert.get('message', 'No description provided.')}\n"
        f"Timestamp: {alert.get('created_at') or alert.get('timestamp') or _utc_iso()}"
    )

    try:
        response = _sns_client().publish(
            TopicArn=topic_arn,
            Subject=f"[CRITICAL] Fleet Alert - {vehicle_id} ({fault_type})"[:100],
            Message=message_text,
        )
        return {"sent": True, "message_id": response.get("MessageId")}
    except (BotoCoreError, ClientError, RuntimeError, ValueError) as exc:
        return {"sent": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# C. AWS IoT Core Telemetry Publishing
# ---------------------------------------------------------------------------


def iot_telemetry_topic(vehicle_id: str) -> str:
    """Return the standard MQTT topic for a vehicle's telemetry stream."""
    return f"fleet/vehicles/{str(vehicle_id).strip()}/telemetry"


def publish_telemetry_to_iot(reading: dict) -> dict:
    """Publish one telemetry payload to AWS IoT Core (optional)."""
    vehicle_id = str(reading.get("vehicle_id", "")).strip()
    if not vehicle_id:
        return {"published": False, "reason": "vehicle_id is required."}

    if not os.environ.get("AWS_IOT_ENDPOINT", "").strip():
        return {"published": False, "reason": "AWS_IOT_ENDPOINT is not configured."}

    topic = iot_telemetry_topic(vehicle_id)
    payload = {
        "vehicle_id": vehicle_id,
        "timestamp": reading.get("recorded_at") or reading.get("timestamp") or _utc_iso(),
        "engine_temperature": reading.get("engine_temperature"),
        "engine_health": reading.get("engine_health"),
        "battery_voltage": reading.get("battery_voltage"),
        "usage_hours": reading.get("usage_hours"),
    }

    try:
        _iot_data_client().publish(
            topic=topic,
            qos=1,
            payload=json.dumps(payload).encode("utf-8"),
        )
        return {"published": True, "topic": topic}
    except (BotoCoreError, ClientError, RuntimeError, ValueError) as exc:
        return {"published": False, "topic": topic, "error": str(exc)}


def publish_telemetry_batch(readings: list[dict]) -> list[dict]:
    """Store readings in DynamoDB and publish to IoT Core when AWS mode is enabled."""
    if not is_aws_mode_enabled():
        return []
    outcomes: list[dict] = []
    for reading in readings:
        item_result = {"vehicle_id": reading.get("vehicle_id")}
        try:
            item_result["dynamodb"] = put_telemetry(reading)
        except Exception as exc:
            item_result["dynamodb"] = {"ok": False, "error": str(exc)}
        item_result["iot"] = publish_telemetry_to_iot(reading)
        outcomes.append(item_result)
    return outcomes


# ---------------------------------------------------------------------------
# D. Amazon CloudWatch Metrics
# ---------------------------------------------------------------------------


def publish_fleet_metrics(metrics: dict) -> dict:
    """Publish fleet health summary metrics to Amazon CloudWatch."""
    if not is_aws_mode_enabled():
        return {"published": False, "reason": "AWS_MODE is not enabled."}

    metric_data = [
        {
            "MetricName": "ActiveVehicleCount",
            "Value": float(metrics.get("active_vehicles", 0)),
            "Unit": "Count",
        },
        {
            "MetricName": "HealthyVehicleCount",
            "Value": float(metrics.get("healthy_vehicles", 0)),
            "Unit": "Count",
        },
        {
            "MetricName": "WarningVehicleCount",
            "Value": float(metrics.get("warning_vehicles", 0)),
            "Unit": "Count",
        },
        {
            "MetricName": "CriticalVehicleCount",
            "Value": float(metrics.get("critical_vehicles", 0)),
            "Unit": "Count",
        },
        {
            "MetricName": "TelemetryProcessedCount",
            "Value": float(metrics.get("telemetry_processed", 0)),
            "Unit": "Count",
        },
        {
            "MetricName": "AverageFleetHealth",
            "Value": float(metrics.get("average_health_score", 0.0)),
            "Unit": "Percent",
        },
    ]

    try:
        _cloudwatch_client().put_metric_data(
            Namespace=CLOUDWATCH_NAMESPACE,
            MetricData=metric_data,
        )
        return {"published": True, "namespace": CLOUDWATCH_NAMESPACE, "count": len(metric_data)}
    except (BotoCoreError, ClientError, RuntimeError, ValueError) as exc:
        return {"published": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# E. Safe Sync Helper & AWS Lambda-Ready Functions
# ---------------------------------------------------------------------------


def sync_evaluation_to_aws(result: dict, created_alerts: list[dict] | None = None) -> dict:
    """Safely mirror a health evaluation and its new alerts to AWS services."""
    if not is_aws_mode_enabled():
        return {"synced": False, "reason": "LOCAL MODE active."}

    summary: dict[str, Any] = {"synced": True, "health": None, "alerts": [], "sns": []}
    try:
        summary["health"] = put_health_result(result)
    except Exception as exc:
        summary["health"] = {"ok": False, "error": str(exc)}

    for alert in created_alerts or []:
        try:
            summary["alerts"].append(put_alert(alert))
        except Exception as exc:
            summary["alerts"].append({"ok": False, "error": str(exc)})
        summary["sns"].append(send_critical_alert_notification(alert))

    return summary


def lambda_evaluate_vehicle(event: dict, _context: Any = None) -> dict:
    """AWS Lambda-compatible handler to evaluate one vehicle's telemetry.

    Accepts either ``{"telemetry": {...}}`` (IoT Rule payload) or
    ``{"vehicle_id": "CF-1001"}`` (SQLite lookup).
    """
    import health_calculator

    if not isinstance(event, dict):
        return {"statusCode": 400, "body": {"error": "Event payload must be a JSON object."}}

    telemetry = event.get("telemetry")
    vehicle_id = event.get("vehicle_id")

    if isinstance(telemetry, dict):
        result = health_calculator.evaluate_telemetry(telemetry, vehicle_id=vehicle_id)
    elif isinstance(vehicle_id, str) and vehicle_id.strip():
        result = health_calculator.evaluate_vehicle_health(vehicle_id.strip())
    else:
        return {
            "statusCode": 400,
            "body": {"error": "Provide either 'telemetry' dict or 'vehicle_id'."},
        }

    return {"statusCode": 200, "body": result}


def lambda_process_alerts(event: dict, _context: Any = None) -> dict:
    """AWS Lambda-compatible handler to inspect faults and trigger SNS notifications."""
    eval_response = lambda_evaluate_vehicle(event, _context)
    if eval_response["statusCode"] != 200:
        return eval_response

    result = eval_response["body"]
    faults = result.get("faults") or []
    notifications = []
    for fault in faults:
        alert_payload = {
            "vehicle_id": result.get("vehicle_id"),
            "alert_type": fault.get("fault_type"),
            "severity": fault.get("severity"),
            "message": fault.get("message"),
            "status": "Open",
            "timestamp": _utc_iso(),
        }
        notifications.append(send_critical_alert_notification(alert_payload))

    return {
        "statusCode": 200,
        "body": {
            "vehicle_id": result.get("vehicle_id"),
            "health_score": result.get("health_score"),
            "status": result.get("status"),
            "fault_count": len(faults),
            "notifications": notifications,
        },
    }


if __name__ == "__main__":
    print(json.dumps(get_aws_config(), indent=2))
