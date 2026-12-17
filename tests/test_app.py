"""Automated test suite for MediStock."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

from botocore.exceptions import ClientError

from medistock import create_app
from medistock.auth import hash_password, verify_password
from medistock.storage import DynamoDBStorage, enrich_medicine_status


class MediStockAppTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_file = os.path.join(self.temp_dir.name, "test_data.json")
        self.mock_sns = MagicMock()
        self.mock_sns.publish.return_value = {"MessageId": "msg-12345"}

        self.app = create_app(
            test_config={
                "TESTING": True,
                "SECRET_KEY": "test-secret",
                "STORAGE_MODE": "local",
                "LOCAL_DATA_FILE": self.data_file,
                "SNS_ENABLED": True,
                "SNS_TOPIC_ARN": "arn:aws:sns:us-east-1:123456789012:medistock-alerts",
                "EXPIRY_WARNING_DAYS": 30,
            },
            sns_client=self.mock_sns,
        )
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _register(
        self,
        username: str,
        password: str = "secret123",
        role: str = "admin",
        email: str | None = None,
    ):
        return self.client.post(
            "/register",
            data={
                "full_name": f"{username.title()} User",
                "username": username,
                "email": email or f"{username}@hospital.org",
                "role": role,
                "password": password,
                "confirm_password": password,
            },
            follow_redirects=True,
        )

    def _login(self, username: str, password: str = "secret123"):
        return self.client.post(
            "/login",
            data={"username": username, "password": password},
            follow_redirects=True,
        )

    def _logout(self):
        return self.client.post("/logout", follow_redirects=True)

    def test_health_endpoint(self) -> None:
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        payload = resp.get_json()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["storage_mode"], "local")

    def test_password_hashing(self) -> None:
        pw_hash = hash_password("StrongPass!2026")
        self.assertNotEqual(pw_hash, "StrongPass!2026")
        self.assertTrue(verify_password(pw_hash, "StrongPass!2026"))
        self.assertFalse(verify_password(pw_hash, "wrong"))

    def test_authentication_and_first_user_admin_privilege(self) -> None:
        resp = self.client.get("/dashboard")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.headers["Location"])

        resp = self._register("alice", role="admin")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Account created with role &#39;admin&#39;", resp.data)

        resp = self._register("bob", role="admin")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Account created with role &#39;staff&#39;", resp.data)

        resp = self._login("alice", password="wrong")
        self.assertIn(b"Invalid username or password", resp.data)

        resp = self._login("alice")
        self.assertIn(b"Inventory Dashboard", resp.data)

    def test_medicine_crud_filtering_and_sns_low_stock_alert(self) -> None:
        self._register("admin1", role="admin")
        self._login("admin1")

        future_date = (date.today() + timedelta(days=180)).isoformat()
        soon_date = (date.today() + timedelta(days=10)).isoformat()

        resp = self.client.post(
            "/medicines/new",
            data={
                "name": "Paracetamol 500mg",
                "category": "Analgesic",
                "batch_number": "PCM-01",
                "manufacturer": "Apex",
                "supplier": "MedSupply",
                "unit": "Tablets",
                "quantity": "100",
                "threshold": "25",
                "expiry_date": future_date,
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Paracetamol 500mg", resp.data)
        self.mock_sns.publish.assert_not_called()

        resp = self.client.post(
            "/medicines/new",
            data={
                "name": "Insulin Glargine",
                "category": "Endocrinology",
                "batch_number": "INS-09",
                "manufacturer": "BioCare",
                "supplier": "ColdChain",
                "unit": "Vials",
                "quantity": "5",
                "threshold": "20",
                "expiry_date": soon_date,
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Low-stock alert triggered", resp.data)
        self.mock_sns.publish.assert_called_once()
        sns_kwargs = self.mock_sns.publish.call_args.kwargs
        self.assertIn("Insulin Glargine", sns_kwargs["Subject"])
        self.assertIn("Current Quantity: 5 Vials", sns_kwargs["Message"])

        resp = self.client.get("/medicines?status=low")
        self.assertIn(b"Insulin Glargine", resp.data)
        self.assertNotIn(b"Paracetamol 500mg", resp.data)

        resp = self.client.get("/medicines?q=PCM-01")
        self.assertIn(b"Paracetamol 500mg", resp.data)
        self.assertNotIn(b"Insulin Glargine", resp.data)

        storage = self.app.extensions["storage"]
        paracetamol = [m for m in storage.list_medicines() if m["name"] == "Paracetamol 500mg"][0]
        resp = self.client.post(
            f"/medicines/{paracetamol['medicine_id']}/adjust",
            data={"delta": "-85"},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.mock_sns.publish.call_count, 2)

        resp = self.client.post(
            f"/medicines/{paracetamol['medicine_id']}/delete",
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(b"PCM-01", resp.data)

    def test_rbac_permissions(self) -> None:
        self._register("admin1", role="admin")
        self._register("pharma1", role="pharmacist")
        self._register("staff1", role="staff")

        self._login("admin1")
        self.client.post("/medicines/seed", follow_redirects=True)
        storage = self.app.extensions["storage"]
        med_id = storage.list_medicines()[0]["medicine_id"]
        self._logout()

        self._login("staff1")
        self.assertEqual(self.client.get("/medicines").status_code, 200)
        self.assertEqual(self.client.get("/alerts").status_code, 200)
        self.assertEqual(self.client.get("/medicines/new").status_code, 403)
        self.assertEqual(self.client.post(f"/medicines/{med_id}/delete").status_code, 403)
        self.assertEqual(self.client.post("/alerts/scan").status_code, 403)
        self.assertEqual(self.client.get("/users").status_code, 403)
        self._logout()

        self._login("pharma1")
        self.assertEqual(self.client.get("/medicines/new").status_code, 200)
        self.assertEqual(self.client.post("/alerts/scan", follow_redirects=True).status_code, 200)
        self.assertEqual(self.client.post(f"/medicines/{med_id}/delete").status_code, 403)
        self.assertEqual(self.client.get("/users").status_code, 403)

    def test_expiry_status_enrichment(self) -> None:
        today = date(2026, 6, 1)
        expired = enrich_medicine_status(
            {"quantity": 10, "threshold": 5, "expiry_date": "2026-05-30"},
            expiry_warning_days=30,
            today=today,
        )
        soon = enrich_medicine_status(
            {"quantity": 10, "threshold": 5, "expiry_date": "2026-06-15"},
            expiry_warning_days=30,
            today=today,
        )
        valid = enrich_medicine_status(
            {"quantity": 10, "threshold": 5, "expiry_date": "2026-12-01"},
            expiry_warning_days=30,
            today=today,
        )
        self.assertEqual(expired["expiry_status"], "expired")
        self.assertEqual(soon["expiry_status"], "expiring_soon")
        self.assertEqual(valid["expiry_status"], "valid")


class DynamoDBStorageUnitTestCase(unittest.TestCase):
    def test_dynamodb_storage_decimal_normalization_and_missing_item(self) -> None:
        mock_resource = MagicMock()
        mock_users_table = MagicMock()
        mock_meds_table = MagicMock()
        mock_alerts_table = MagicMock()

        def table_router(name: str):
            return {
                "users": mock_users_table,
                "meds": mock_meds_table,
                "alerts": mock_alerts_table,
            }[name]

        mock_resource.Table.side_effect = table_router

        mock_meds_table.get_item.return_value = {
            "Item": {
                "medicine_id": "m-1",
                "name": "Amoxicillin",
                "category": "Antibiotic",
                "batch_number": "B1",
                "quantity": Decimal("12"),
                "threshold": Decimal("20"),
                "expiry_date": (date.today() + timedelta(days=60)).isoformat(),
            }
        }
        mock_meds_table.delete_item.side_effect = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Missing"}},
            "DeleteItem",
        )

        storage = DynamoDBStorage(
            region_name="us-east-1",
            users_table="users",
            medicines_table="meds",
            alerts_table="alerts",
            resource=mock_resource,
        )

        med = storage.get_medicine("m-1")
        self.assertIsNotNone(med)
        self.assertIsInstance(med["quantity"], int)
        self.assertEqual(med["quantity"], 12)
        self.assertTrue(med["is_low_stock"])
        self.assertFalse(storage.delete_medicine("does-not-exist"))


if __name__ == "__main__":
    unittest.main()
