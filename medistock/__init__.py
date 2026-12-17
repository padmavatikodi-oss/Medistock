"""MediStock Flask application factory."""

from __future__ import annotations

from typing import Any

from flask import Flask, g, render_template

from config import Config
from medistock.auth import load_logged_in_user
from medistock.notifications import NotificationService
from medistock.routes import bp
from medistock.storage import build_storage


def create_app(
    test_config: dict[str, Any] | None = None,
    storage_backend: Any = None,
    sns_client: Any = None,
) -> Flask:
    """Create and configure the MediStock Flask application."""
    app = Flask(
        __name__,
        template_folder="../templates",
        static_folder="../static",
    )
    app.config.from_object(Config)

    if test_config:
        app.config.update(test_config)

    storage = storage_backend or build_storage(app.config)
    notifier = NotificationService(
        storage=storage,
        sns_enabled=bool(app.config.get("SNS_ENABLED", False)),
        topic_arn=str(app.config.get("SNS_TOPIC_ARN", "")),
        region_name=str(app.config.get("AWS_REGION", "us-east-1")),
        sns_client=sns_client,
    )

    app.extensions["storage"] = storage
    app.extensions["notifier"] = notifier

    app.before_request(load_logged_in_user)

    @app.context_processor
    def inject_globals() -> dict[str, Any]:
        return {
            "current_user": g.get("current_user"),
            "storage_backend_name": storage.backend_name,
            "sns_enabled": bool(app.config.get("SNS_ENABLED", False)),
        }

    @app.errorhandler(404)
    def not_found(_err):
        return (
            render_template(
                "error.html",
                code=404,
                title="Page Not Found",
                message="The requested page could not be found.",
            ),
            404,
        )

    @app.errorhandler(500)
    def server_error(_err):
        return (
            render_template(
                "error.html",
                code=500,
                title="Server Error",
                message="An unexpected error occurred while processing your request.",
            ),
            500,
        )

    app.register_blueprint(bp)
    return app
