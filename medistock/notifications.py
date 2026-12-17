"""Automated low-stock notification service using Amazon SNS with local fallback."""

from __future__ import annotations

import logging
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from medistock.storage import BaseStorage

logger = logging.getLogger(__name__)


class NotificationService:
    """Publishes low-stock alerts to Amazon SNS and persists an alert log."""

    def __init__(
        self,
        storage: BaseStorage,
        sns_enabled: bool = False,
        topic_arn: str = "",
        region_name: str = "us-east-1",
        sns_client: Any = None,
    ) -> None:
        self.storage = storage
        self.sns_enabled = sns_enabled
        self.topic_arn = topic_arn
        self.region_name = region_name
        self._sns_client = sns_client

    def _get_sns_client(self) -> Any:
        if self._sns_client is None:
            self._sns_client = boto3.client("sns", region_name=self.region_name)
        return self._sns_client

    def check_and_notify(
        self, medicine: dict[str, Any], triggered_by: str = "system"
    ) -> dict[str, Any] | None:
        """Check if medicine quantity is below threshold and trigger alert if needed."""
        qty = int(medicine.get("quantity", 0))
        threshold = int(medicine.get("threshold", 0))

        if qty >= threshold:
            return None

        subject = f"[MediStock Alert] Low Stock: {medicine['name']}"
        message = (
            f"LOW STOCK NOTIFICATION - MediStock\n"
            f"Medicine: {medicine['name']}\n"
            f"Category: {medicine.get('category', 'N/A')}\n"
            f"Batch Number: {medicine.get('batch_number', 'N/A')}\n"
            f"Current Quantity: {qty} {medicine.get('unit', 'Units')}\n"
            f"Defined Threshold: {threshold} {medicine.get('unit', 'Units')}\n"
            f"Expiry Date: {medicine.get('expiry_date', 'N/A')}\n"
            f"Updated By: {triggered_by}\n"
            f"Action Required: Please restock immediately."
        )

        channel = "local"
        status = "logged_locally"

        if self.sns_enabled and self.topic_arn:
            channel = "sns"
            try:
                client = self._get_sns_client()
                response = client.publish(
                    TopicArn=self.topic_arn,
                    Subject=subject[:100],
                    Message=message,
                )
                msg_id = response.get("MessageId", "")
                status = f"sns_sent ({msg_id})" if msg_id else "sns_sent"
            except (BotoCoreError, ClientError) as exc:
                logger.exception("Failed to publish SNS alert for %s", medicine["name"])
                status = f"sns_failed: {exc}"
        else:
            logger.warning(
                "LOCAL LOW-STOCK ALERT: %s (qty=%s < threshold=%s)",
                medicine["name"],
                qty,
                threshold,
            )

        return self.storage.create_alert(
            {
                "medicine_id": medicine["medicine_id"],
                "medicine_name": medicine["name"],
                "batch_number": medicine.get("batch_number", ""),
                "quantity": qty,
                "threshold": threshold,
                "channel": channel,
                "status": status,
                "message": message,
                "triggered_by": triggered_by,
            }
        )

    def scan_all_low_stock(
        self, expiry_warning_days: int = 30, triggered_by: str = "manual_scan"
    ) -> list[dict[str, Any]]:
        """Scan entire inventory and emit alerts for all low-stock items."""
        low_items = self.storage.list_medicines(
            status="low", expiry_warning_days=expiry_warning_days
        )
        alerts = []
        for med in low_items:
            alert = self.check_and_notify(med, triggered_by=triggered_by)
            if alert:
                alerts.append(alert)
        return alerts
