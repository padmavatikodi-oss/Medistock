"""Provision Amazon DynamoDB tables and optional Amazon SNS topic for MediStock."""

from __future__ import annotations

import argparse
import sys

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from config import Config


def ensure_dynamodb_table(
    client,
    table_name: str,
    partition_key: str,
) -> None:
    """Create a DynamoDB table with PAY_PER_REQUEST billing if it does not exist."""
    existing = client.list_tables().get("TableNames", [])
    if table_name in existing:
        print(f"[OK] DynamoDB table already exists: {table_name}")
        return

    print(f"[..] Creating DynamoDB table: {table_name} (key={partition_key})")
    client.create_table(
        TableName=table_name,
        AttributeDefinitions=[
            {"AttributeName": partition_key, "AttributeType": "S"}
        ],
        KeySchema=[{"AttributeName": partition_key, "KeyType": "HASH"}],
        BillingMode="PAY_PER_REQUEST",
    )
    waiter = client.get_waiter("table_exists")
    waiter.wait(TableName=table_name)
    print(f"[OK] Created DynamoDB table: {table_name}")


def setup_sns_topic(sns_client, topic_name: str, email: str | None) -> str:
    """Create an SNS topic and optionally subscribe an email address."""
    resp = sns_client.create_topic(Name=topic_name)
    topic_arn = resp["TopicArn"]
    print(f"[OK] SNS Topic ARN: {topic_arn}")

    if email:
        sns_client.subscribe(TopicArn=topic_arn, Protocol="email", Endpoint=email)
        print(f"[OK] Subscribed {email}. Confirm the subscription via the AWS email link.")

    return topic_arn


def main() -> int:
    parser = argparse.ArgumentParser(description="Provision AWS resources for MediStock")
    parser.add_argument("--region", default=Config.AWS_REGION, help="AWS region")
    parser.add_argument(
        "--endpoint-url",
        default=Config.DYNAMODB_ENDPOINT_URL,
        help="Optional DynamoDB endpoint URL (e.g., http://localhost:8000)",
    )
    parser.add_argument(
        "--sns-topic-name",
        default="medistock-low-stock-alerts",
        help="Amazon SNS topic name",
    )
    parser.add_argument(
        "--sns-email",
        default="",
        help="Optional email address to subscribe to low-stock SNS alerts",
    )
    parser.add_argument(
        "--skip-sns",
        action="store_true",
        help="Skip creating/subscribing the SNS topic",
    )
    args = parser.parse_args()

    try:
        ddb_client = boto3.client(
            "dynamodb",
            region_name=args.region,
            endpoint_url=args.endpoint_url or None,
        )
        ensure_dynamodb_table(ddb_client, Config.DYNAMODB_USERS_TABLE, "user_id")
        ensure_dynamodb_table(ddb_client, Config.DYNAMODB_MEDICINES_TABLE, "medicine_id")
        ensure_dynamodb_table(ddb_client, Config.DYNAMODB_ALERTS_TABLE, "alert_id")

        if not args.skip_sns:
            sns_client = boto3.client("sns", region_name=args.region)
            setup_sns_topic(sns_client, args.sns_topic_name, args.sns_email or None)

    except (BotoCoreError, ClientError) as exc:
        print(f"[ERROR] AWS setup failed: {exc}", file=sys.stderr)
        return 1

    print("\nSetup complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
