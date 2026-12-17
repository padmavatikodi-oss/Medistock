"""Storage backends for MediStock (Local JSON & Amazon DynamoDB)."""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_item(item: dict[str, Any]) -> dict[str, Any]:
    """Convert DynamoDB Decimal values to Python int/float recursively."""
    normalized: dict[str, Any] = {}
    for key, value in item.items():
        if isinstance(value, Decimal):
            normalized[key] = int(value) if value % 1 == 0 else float(value)
        elif isinstance(value, dict):
            normalized[key] = _normalize_item(value)
        elif isinstance(value, list):
            normalized[key] = [
                int(v) if isinstance(v, Decimal) and v % 1 == 0
                else float(v) if isinstance(v, Decimal)
                else v
                for v in value
            ]
        else:
            normalized[key] = value
    return normalized


def enrich_medicine_status(
    med: dict[str, Any], expiry_warning_days: int = 30, today: date | None = None
) -> dict[str, Any]:
    """Attach computed stock_status and expiry_status fields to a medicine dict."""
    enriched = dict(med)
    qty = int(enriched.get("quantity", 0))
    threshold = int(enriched.get("threshold", 0))

    if qty <= 0:
        enriched["stock_status"] = "out_of_stock"
        enriched["is_low_stock"] = True
    elif qty < threshold:
        enriched["stock_status"] = "low"
        enriched["is_low_stock"] = True
    else:
        enriched["stock_status"] = "normal"
        enriched["is_low_stock"] = False

    ref_date = today or date.today()
    expiry_str = enriched.get("expiry_date", "")
    enriched["expiry_status"] = "unknown"
    enriched["days_to_expiry"] = None

    if expiry_str:
        try:
            exp_date = date.fromisoformat(expiry_str)
            delta_days = (exp_date - ref_date).days
            enriched["days_to_expiry"] = delta_days
            if delta_days < 0:
                enriched["expiry_status"] = "expired"
            elif delta_days <= expiry_warning_days:
                enriched["expiry_status"] = "expiring_soon"
            else:
                enriched["expiry_status"] = "valid"
        except ValueError:
            enriched["expiry_status"] = "unknown"

    return enriched


class BaseStorage:
    """Abstract storage contract implemented by LocalJsonStorage and DynamoDBStorage."""

    backend_name: str = "base"

    def count_users(self) -> int:
        raise NotImplementedError

    def list_users(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def create_user(self, user_data: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def update_user_role(self, user_id: str, role: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def update_user_profile(
        self, user_id: str, full_name: str, email: str
    ) -> dict[str, Any] | None:
        raise NotImplementedError

    def list_medicines(
        self,
        search: str = "",
        category: str = "",
        status: str = "",
        expiry_warning_days: int = 30,
    ) -> list[dict[str, Any]]:
        raise NotImplementedError

    def get_medicine(
        self, medicine_id: str, expiry_warning_days: int = 30
    ) -> dict[str, Any] | None:
        raise NotImplementedError

    def create_medicine(self, med_data: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def update_medicine(
        self, medicine_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        raise NotImplementedError

    def delete_medicine(self, medicine_id: str) -> bool:
        raise NotImplementedError

    def list_alerts(self, limit: int = 100) -> list[dict[str, Any]]:
        raise NotImplementedError

    def create_alert(self, alert_data: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


def _filter_medicines(
    items: list[dict[str, Any]],
    search: str,
    category: str,
    status: str,
    expiry_warning_days: int,
) -> list[dict[str, Any]]:
    """Apply consistent filtering and sorting across storage backends."""
    enriched = [enrich_medicine_status(m, expiry_warning_days) for m in items]
    q = search.strip().lower()
    cat = category.strip().lower()
    st = status.strip().lower()

    results = []
    for med in enriched:
        if q:
            haystack = " ".join(
                str(med.get(field, "")).lower()
                for field in ("name", "batch_number", "manufacturer", "category", "supplier")
            )
            if q not in haystack:
                continue
        if cat and str(med.get("category", "")).lower() != cat:
            continue
        if st:
            if st == "low" and not med["is_low_stock"]:
                continue
            elif st == "out_of_stock" and med["stock_status"] != "out_of_stock":
                continue
            elif st == "normal" and med["stock_status"] != "normal":
                continue
            elif st == "expiring" and med["expiry_status"] not in ("expired", "expiring_soon"):
                continue
            elif st == "expired" and med["expiry_status"] != "expired":
                continue
        results.append(med)

    results.sort(key=lambda m: (not m["is_low_stock"], str(m.get("name", "")).lower()))
    return results


class LocalJsonStorage(BaseStorage):
    """Thread-safe JSON file storage for local development and testing without AWS."""

    backend_name = "Local JSON Store"

    def __init__(self, file_path: str) -> None:
        self.file_path = file_path
        self._lock = threading.Lock()
        parent = os.path.dirname(file_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if not os.path.exists(self.file_path):
            self._write_data({"users": [], "medicines": [], "alerts": []})

    def _read_data(self) -> dict[str, list[dict[str, Any]]]:
        with open(self.file_path, "r", encoding="utf-8") as fh:
            return json.load(fh)

    def _write_data(self, data: dict[str, list[dict[str, Any]]]) -> None:
        tmp_path = f"{self.file_path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp_path, self.file_path)

    def count_users(self) -> int:
        with self._lock:
            return len(self._read_data().get("users", []))

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            users = list(self._read_data().get("users", []))
        users.sort(key=lambda u: u.get("created_at", ""))
        return users

    def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        target = username.strip().lower()
        with self._lock:
            for user in self._read_data().get("users", []):
                if user.get("username", "").lower() == target:
                    return dict(user)
        return None

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        with self._lock:
            for user in self._read_data().get("users", []):
                if user.get("user_id") == user_id:
                    return dict(user)
        return None

    def create_user(self, user_data: dict[str, Any]) -> dict[str, Any]:
        record = {
            "user_id": user_data.get("user_id") or str(uuid.uuid4()),
            "username": user_data["username"].strip().lower(),
            "full_name": user_data["full_name"].strip(),
            "email": user_data["email"].strip().lower(),
            "role": user_data["role"],
            "password_hash": user_data["password_hash"],
            "created_at": user_data.get("created_at") or utc_now_iso(),
        }
        with self._lock:
            data = self._read_data()
            for existing in data["users"]:
                if existing["username"].lower() == record["username"]:
                    raise ValueError("Username already exists.")
            data["users"].append(record)
            self._write_data(data)
        return dict(record)

    def update_user_role(self, user_id: str, role: str) -> dict[str, Any] | None:
        with self._lock:
            data = self._read_data()
            for user in data["users"]:
                if user.get("user_id") == user_id:
                    user["role"] = role
                    self._write_data(data)
                    return dict(user)
        return None

    def update_user_profile(
        self, user_id: str, full_name: str, email: str
    ) -> dict[str, Any] | None:
        clean_email = email.strip().lower()
        with self._lock:
            data = self._read_data()
            for user in data["users"]:
                if user.get("user_id") != user_id and str(user.get("email") or "").lower() == clean_email:
                    raise ValueError("That email address is already in use.")
            for user in data["users"]:
                if user.get("user_id") == user_id:
                    user["full_name"] = full_name.strip()
                    user["email"] = clean_email
                    self._write_data(data)
                    return dict(user)
        return None

    def list_medicines(
        self,
        search: str = "",
        category: str = "",
        status: str = "",
        expiry_warning_days: int = 30,
    ) -> list[dict[str, Any]]:
        with self._lock:
            items = [dict(m) for m in self._read_data().get("medicines", [])]
        return _filter_medicines(items, search, category, status, expiry_warning_days)

    def get_medicine(
        self, medicine_id: str, expiry_warning_days: int = 30
    ) -> dict[str, Any] | None:
        with self._lock:
            for med in self._read_data().get("medicines", []):
                if med.get("medicine_id") == medicine_id:
                    return enrich_medicine_status(med, expiry_warning_days)
        return None

    def create_medicine(self, med_data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        record = {
            "medicine_id": med_data.get("medicine_id") or str(uuid.uuid4()),
            "name": med_data["name"].strip(),
            "category": med_data["category"].strip(),
            "batch_number": med_data["batch_number"].strip(),
            "manufacturer": med_data.get("manufacturer", "").strip(),
            "supplier": med_data.get("supplier", "").strip(),
            "unit": med_data.get("unit", "Units").strip(),
            "quantity": int(med_data["quantity"]),
            "threshold": int(med_data["threshold"]),
            "price": float(med_data.get("price", 0)),
            "expiry_date": med_data["expiry_date"].strip(),
            "created_at": now,
            "updated_at": now,
            "updated_by": med_data.get("updated_by", "system"),
        }
        with self._lock:
            data = self._read_data()
            data["medicines"].append(record)
            self._write_data(data)
        return dict(record)

    def update_medicine(
        self, medicine_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        with self._lock:
            data = self._read_data()
            for idx, med in enumerate(data["medicines"]):
                if med.get("medicine_id") == medicine_id:
                    updated = dict(med)
                    for key, value in updates.items():
                        if key in ("quantity", "threshold"):
                            updated[key] = int(value)
                        elif key == "price":
                            updated[key] = float(value)
                        elif isinstance(value, str):
                            updated[key] = value.strip()
                        else:
                            updated[key] = value
                    updated["updated_at"] = utc_now_iso()
                    data["medicines"][idx] = updated
                    self._write_data(data)
                    return dict(updated)
        return None

    def delete_medicine(self, medicine_id: str) -> bool:
        with self._lock:
            data = self._read_data()
            before = len(data["medicines"])
            data["medicines"] = [
                m for m in data["medicines"] if m.get("medicine_id") != medicine_id
            ]
            if len(data["medicines"]) < before:
                self._write_data(data)
                return True
        return False

    def list_alerts(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            alerts = [dict(a) for a in self._read_data().get("alerts", [])]
        alerts.sort(key=lambda a: a.get("created_at", ""), reverse=True)
        return alerts[:limit]

    def create_alert(self, alert_data: dict[str, Any]) -> dict[str, Any]:
        record = {
            "alert_id": alert_data.get("alert_id") or str(uuid.uuid4()),
            "medicine_id": alert_data["medicine_id"],
            "medicine_name": alert_data["medicine_name"],
            "batch_number": alert_data.get("batch_number", ""),
            "quantity": int(alert_data["quantity"]),
            "threshold": int(alert_data["threshold"]),
            "channel": alert_data.get("channel", "local"),
            "status": alert_data.get("status", "logged"),
            "message": alert_data["message"],
            "triggered_by": alert_data.get("triggered_by", "system"),
            "created_at": alert_data.get("created_at") or utc_now_iso(),
        }
        with self._lock:
            data = self._read_data()
            data["alerts"].append(record)
            self._write_data(data)
        return dict(record)


class DynamoDBStorage(BaseStorage):
    """Amazon DynamoDB backend using boto3."""

    backend_name = "Amazon DynamoDB"

    def __init__(
        self,
        region_name: str,
        users_table: str,
        medicines_table: str,
        alerts_table: str,
        endpoint_url: str | None = None,
        resource: Any = None,
    ) -> None:
        self.dynamodb = resource or boto3.resource(
            "dynamodb", region_name=region_name, endpoint_url=endpoint_url
        )
        self.users_table = self.dynamodb.Table(users_table)
        self.medicines_table = self.dynamodb.Table(medicines_table)
        self.alerts_table = self.dynamodb.Table(alerts_table)

    def _scan_all(self, table: Any) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        response = table.scan()
        items.extend(_normalize_item(item) for item in response.get("Items", []))
        while "LastEvaluatedKey" in response:
            response = table.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
            items.extend(_normalize_item(item) for item in response.get("Items", []))
        return items

    def count_users(self) -> int:
        response = self.users_table.scan(Select="COUNT")
        return int(response.get("Count", 0))

    def list_users(self) -> list[dict[str, Any]]:
        users = self._scan_all(self.users_table)
        users.sort(key=lambda u: u.get("created_at", ""))
        return users

    def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        target = username.strip().lower()
        for user in self._scan_all(self.users_table):
            if user.get("username", "").lower() == target:
                return user
        return None

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        response = self.users_table.get_item(Key={"user_id": user_id})
        item = response.get("Item")
        return _normalize_item(item) if item else None

    def create_user(self, user_data: dict[str, Any]) -> dict[str, Any]:
        username = user_data["username"].strip().lower()
        if self.get_user_by_username(username):
            raise ValueError("Username already exists.")
        record = {
            "user_id": user_data.get("user_id") or str(uuid.uuid4()),
            "username": username,
            "full_name": user_data["full_name"].strip(),
            "email": user_data["email"].strip().lower(),
            "role": user_data["role"],
            "password_hash": user_data["password_hash"],
            "created_at": user_data.get("created_at") or utc_now_iso(),
        }
        self.users_table.put_item(Item=record)
        return record

    def update_user_role(self, user_id: str, role: str) -> dict[str, Any] | None:
        try:
            response = self.users_table.update_item(
                Key={"user_id": user_id},
                UpdateExpression="SET #r = :role",
                ExpressionAttributeNames={"#r": "role"},
                ExpressionAttributeValues={":role": role},
                ConditionExpression="attribute_exists(user_id)",
                ReturnValues="ALL_NEW",
            )
            return _normalize_item(response["Attributes"])
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise

    def update_user_profile(
        self, user_id: str, full_name: str, email: str
    ) -> dict[str, Any] | None:
        clean_email = email.strip().lower()
        for user in self._scan_all(self.users_table):
            if user.get("user_id") != user_id and str(user.get("email") or "").lower() == clean_email:
                raise ValueError("That email address is already in use.")
        try:
            response = self.users_table.update_item(
                Key={"user_id": user_id},
                UpdateExpression="SET #n = :name, #e = :email",
                ExpressionAttributeNames={"#n": "full_name", "#e": "email"},
                ExpressionAttributeValues={":name": full_name.strip(), ":email": clean_email},
                ConditionExpression="attribute_exists(user_id)",
                ReturnValues="ALL_NEW",
            )
            return _normalize_item(response["Attributes"])
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise

    def list_medicines(
        self,
        search: str = "",
        category: str = "",
        status: str = "",
        expiry_warning_days: int = 30,
    ) -> list[dict[str, Any]]:
        items = self._scan_all(self.medicines_table)
        return _filter_medicines(items, search, category, status, expiry_warning_days)

    def get_medicine(
        self, medicine_id: str, expiry_warning_days: int = 30
    ) -> dict[str, Any] | None:
        response = self.medicines_table.get_item(Key={"medicine_id": medicine_id})
        item = response.get("Item")
        if not item:
            return None
        return enrich_medicine_status(_normalize_item(item), expiry_warning_days)

    def create_medicine(self, med_data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        record = {
            "medicine_id": med_data.get("medicine_id") or str(uuid.uuid4()),
            "name": med_data["name"].strip(),
            "category": med_data["category"].strip(),
            "batch_number": med_data["batch_number"].strip(),
            "manufacturer": med_data.get("manufacturer", "").strip(),
            "supplier": med_data.get("supplier", "").strip(),
            "unit": med_data.get("unit", "Units").strip(),
            "quantity": int(med_data["quantity"]),
            "threshold": int(med_data["threshold"]),
            "price": Decimal(str(med_data.get("price", 0))),
            "expiry_date": med_data["expiry_date"].strip(),
            "created_at": now,
            "updated_at": now,
            "updated_by": med_data.get("updated_by", "system"),
        }
        self.medicines_table.put_item(Item=record)
        return record

    def update_medicine(
        self, medicine_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        expr_parts = []
        expr_names: dict[str, str] = {}
        expr_values: dict[str, Any] = {}

        clean_updates = dict(updates)
        clean_updates["updated_at"] = utc_now_iso()

        for idx, (key, value) in enumerate(clean_updates.items()):
            name_placeholder = f"#k{idx}"
            val_placeholder = f":v{idx}"
            expr_names[name_placeholder] = key
            if key in ("quantity", "threshold"):
                expr_values[val_placeholder] = int(value)
            elif key == "price":
                expr_values[val_placeholder] = Decimal(str(value))
            elif isinstance(value, str):
                expr_values[val_placeholder] = value.strip()
            else:
                expr_values[val_placeholder] = value
            expr_parts.append(f"{name_placeholder} = {val_placeholder}")

        try:
            response = self.medicines_table.update_item(
                Key={"medicine_id": medicine_id},
                UpdateExpression="SET " + ", ".join(expr_parts),
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
                ConditionExpression="attribute_exists(medicine_id)",
                ReturnValues="ALL_NEW",
            )
            return _normalize_item(response["Attributes"])
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise

    def delete_medicine(self, medicine_id: str) -> bool:
        try:
            self.medicines_table.delete_item(
                Key={"medicine_id": medicine_id},
                ConditionExpression="attribute_exists(medicine_id)",
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def list_alerts(self, limit: int = 100) -> list[dict[str, Any]]:
        alerts = self._scan_all(self.alerts_table)
        alerts.sort(key=lambda a: a.get("created_at", ""), reverse=True)
        return alerts[:limit]

    def create_alert(self, alert_data: dict[str, Any]) -> dict[str, Any]:
        record = {
            "alert_id": alert_data.get("alert_id") or str(uuid.uuid4()),
            "medicine_id": alert_data["medicine_id"],
            "medicine_name": alert_data["medicine_name"],
            "batch_number": alert_data.get("batch_number", ""),
            "quantity": int(alert_data["quantity"]),
            "threshold": int(alert_data["threshold"]),
            "channel": alert_data.get("channel", "sns"),
            "status": alert_data.get("status", "sent"),
            "message": alert_data["message"],
            "triggered_by": alert_data.get("triggered_by", "system"),
            "created_at": alert_data.get("created_at") or utc_now_iso(),
        }
        self.alerts_table.put_item(Item=record)
        return record


def build_storage(config: Any) -> BaseStorage:
    """Create the configured storage backend from Flask config."""
    mode = str(config.get("STORAGE_MODE", "local")).lower()
    if mode == "aws":
        try:
            return DynamoDBStorage(
                region_name=config["AWS_REGION"],
                users_table=config["DYNAMODB_USERS_TABLE"],
                medicines_table=config["DYNAMODB_MEDICINES_TABLE"],
                alerts_table=config["DYNAMODB_ALERTS_TABLE"],
                endpoint_url=config.get("DYNAMODB_ENDPOINT_URL"),
            )
        except (BotoCoreError, ClientError) as exc:
            raise RuntimeError(f"Failed to initialize Amazon DynamoDB storage: {exc}") from exc

    return LocalJsonStorage(config["LOCAL_DATA_FILE"])


def seed_sample_medicines(storage: BaseStorage, updated_by: str = "system") -> int:
    """Populate sample hospital medicines if inventory is currently empty."""
    if storage.list_medicines():
        return 0

    today = date.today()
    samples = [
        {
            "name": "Amoxicillin 500mg",
            "category": "Antibiotic",
            "batch_number": "AMX-2026-01",
            "manufacturer": "MedCore Pharma",
            "supplier": "HealthSupply Co.",
            "unit": "Capsules",
            "quantity": 120,
            "threshold": 50,
            "expiry_date": (today + timedelta(days=240)).isoformat(),
            "updated_by": updated_by,
        },
        {
            "name": "Insulin Glargine 100U/mL",
            "category": "Endocrinology",
            "batch_number": "INS-2026-14",
            "manufacturer": "BioCare Labs",
            "supplier": "ColdChain Meds",
            "unit": "Vials",
            "quantity": 8,
            "threshold": 15,
            "expiry_date": (today + timedelta(days=20)).isoformat(),
            "updated_by": updated_by,
        },
        {
            "name": "Paracetamol 500mg",
            "category": "Analgesic",
            "batch_number": "PCM-2026-09",
            "manufacturer": "Apex Healthcare",
            "supplier": "HealthSupply Co.",
            "unit": "Tablets",
            "quantity": 300,
            "threshold": 100,
            "expiry_date": (today + timedelta(days=365)).isoformat(),
            "updated_by": updated_by,
        },
        {
            "name": "Epinephrine 1mg/mL",
            "category": "Emergency",
            "batch_number": "EPI-2026-03",
            "manufacturer": "VitalMed Inc.",
            "supplier": "RapidMed Logistics",
            "unit": "Ampoules",
            "quantity": 5,
            "threshold": 20,
            "expiry_date": (today + timedelta(days=120)).isoformat(),
            "updated_by": updated_by,
        },
        {
            "name": "Azithromycin 250mg",
            "category": "Antibiotic",
            "batch_number": "AZM-2025-88",
            "manufacturer": "MedCore Pharma",
            "supplier": "HealthSupply Co.",
            "unit": "Tablets",
            "quantity": 40,
            "threshold": 30,
            "expiry_date": (today - timedelta(days=5)).isoformat(),
            "updated_by": updated_by,
        },
    ]

    for sample in samples:
        storage.create_medicine(sample)
    return len(samples)
