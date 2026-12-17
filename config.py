import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    """Application configuration loaded from environment variables."""

    SECRET_KEY = os.environ.get("SECRET_KEY", "medistock-dev-secret-change-in-production")

    # Storage mode: 'local' (JSON file store) or 'aws' (Amazon DynamoDB + SNS)
    STORAGE_MODE = os.environ.get("STORAGE_MODE", "local").lower()

    # Local storage path (used when STORAGE_MODE == 'local')
    BASE_DIR = os.path.abspath(os.path.dirname(__file__))
    LOCAL_DATA_FILE = os.environ.get(
        "LOCAL_DATA_FILE", os.path.join(BASE_DIR, "data", "medistock_local.json")
    )

    # AWS configuration
    AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
    DYNAMODB_USERS_TABLE = os.environ.get("DYNAMODB_USERS_TABLE", "medistock_users")
    DYNAMODB_MEDICINES_TABLE = os.environ.get("DYNAMODB_MEDICINES_TABLE", "medistock_medicines")
    DYNAMODB_ALERTS_TABLE = os.environ.get("DYNAMODB_ALERTS_TABLE", "medistock_alerts")
    DYNAMODB_ENDPOINT_URL = os.environ.get("DYNAMODB_ENDPOINT_URL") or None

    # Amazon SNS configuration
    SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "")
    SNS_ENABLED = os.environ.get("SNS_ENABLED", "false").lower() == "true"

    # Monitoring thresholds
    EXPIRY_WARNING_DAYS = int(os.environ.get("EXPIRY_WARNING_DAYS", "30"))

    # Session security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
