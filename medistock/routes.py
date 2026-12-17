"""Flask routes for MediStock web application."""

from __future__ import annotations

import csv
import io
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from flask import (
    Blueprint,
    current_app,
    flash,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from medistock.auth import (
    VALID_ROLES,
    hash_password,
    login_required,
    role_required,
    verify_password,
)
from medistock.storage import seed_sample_medicines

bp = Blueprint("main", __name__)


def _storage():
    return current_app.extensions["storage"]


def _notifier():
    return current_app.extensions["notifier"]


def _expiry_days() -> int:
    return int(current_app.config.get("EXPIRY_WARNING_DAYS", 30))


def _price_decimal(value: Any) -> Decimal:
    """Return a safe, non-negative two-decimal price for old or malformed records."""
    try:
        price = Decimal(str(value if value is not None else 0)).quantize(Decimal("0.01"))
        return price if price.is_finite() and price >= 0 else Decimal("0.00")
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0.00")


def _validate_medicine_form(form: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate and parse medicine creation/update form data."""
    errors: list[str] = []
    name = (form.get("name") or "").strip()
    category = (form.get("category") or "").strip()
    batch_number = (form.get("batch_number") or "").strip()
    manufacturer = (form.get("manufacturer") or "").strip()
    supplier = (form.get("supplier") or "").strip()
    unit = (form.get("unit") or "Units").strip() or "Units"
    expiry_date = (form.get("expiry_date") or "").strip()

    if not name:
        errors.append("Medicine name is required.")
    if not category:
        errors.append("Category is required.")
    if not batch_number:
        errors.append("Batch number is required.")

    try:
        quantity = int(form.get("quantity", ""))
        if quantity < 0:
            errors.append("Quantity cannot be negative.")
    except (ValueError, TypeError):
        quantity = 0
        errors.append("Quantity must be a valid whole number.")

    try:
        threshold = int(form.get("threshold", ""))
        if threshold < 0:
            errors.append("Low-stock threshold cannot be negative.")
    except (ValueError, TypeError):
        threshold = 0
        errors.append("Low-stock threshold must be a valid whole number.")

    try:
        price = Decimal((form.get("price") or "0").strip()).quantize(Decimal("0.01"))
        if not price.is_finite() or price < 0:
            errors.append("Price must be a valid amount that is zero or more.")
    except (InvalidOperation, ValueError, TypeError):
        price = Decimal("0.00")
        errors.append("Price must be a valid amount that is zero or more.")

    if not expiry_date:
        errors.append("Expiry date is required.")
    else:
        try:
            date.fromisoformat(expiry_date)
        except ValueError:
            errors.append("Expiry date must be in YYYY-MM-DD format.")

    if errors:
        return None, errors

    return (
        {
            "name": name,
            "category": category,
            "batch_number": batch_number,
            "manufacturer": manufacturer,
            "supplier": supplier,
            "unit": unit,
            "quantity": quantity,
            "threshold": threshold,
            "price": price,
            "expiry_date": expiry_date,
        },
        [],
    )


@bp.route("/")
def index():
    if g.get("current_user"):
        return redirect(url_for("main.dashboard"))
    return redirect(url_for("main.login"))


@bp.route("/health")
def health():
    storage = _storage()
    return jsonify(
        {
            "status": "ok",
            "storage_backend": storage.backend_name,
            "storage_mode": current_app.config.get("STORAGE_MODE"),
            "sns_enabled": current_app.config.get("SNS_ENABLED"),
        }
    )


@bp.route("/register", methods=["GET", "POST"])
def register():
    if g.get("current_user"):
        return redirect(url_for("main.dashboard"))

    storage = _storage()
    is_first_user = storage.count_users() == 0

    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()
        full_name = (request.form.get("full_name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password") or ""
        requested_role = (request.form.get("role") or "staff").strip().lower()

        errors = []
        if len(username) < 3:
            errors.append("Username must be at least 3 characters long.")
        if not full_name:
            errors.append("Full name is required.")
        if "@" not in email or "." not in email:
            errors.append("A valid email address is required.")
        if len(password) < 6:
            errors.append("Password must be at least 6 characters long.")
        if password != confirm_password:
            errors.append("Passwords do not match.")

        if is_first_user:
            role = requested_role if requested_role in VALID_ROLES else "admin"
        else:
            role = requested_role if requested_role in ("pharmacist", "staff") else "staff"

        if not errors and storage.get_user_by_username(username):
            errors.append("Username is already registered.")

        if errors:
            for err in errors:
                flash(err, "danger")
            return render_template(
                "register.html",
                is_first_user=is_first_user,
                form_data=request.form,
            )

        storage.create_user(
            {
                "username": username,
                "full_name": full_name,
                "email": email,
                "role": role,
                "password_hash": hash_password(password),
            }
        )
        flash(
            f"Account created with role '{role}'. Please sign in.",
            "success",
        )
        return redirect(url_for("main.login"))

    return render_template("register.html", is_first_user=is_first_user, form_data={})


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.get("current_user"):
        return redirect(url_for("main.dashboard"))

    storage = _storage()
    has_users = storage.count_users() > 0

    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()
        password = request.form.get("password") or ""

        user = storage.get_user_by_username(username)
        if user is None or not verify_password(user.get("password_hash", ""), password):
            flash("Invalid username or password.", "danger")
            return render_template("login.html", has_users=has_users, username=username)

        session.clear()
        session["user_id"] = user["user_id"]
        session["username"] = user["username"]
        session["role"] = user["role"]
        flash(f"Welcome back, {user['full_name']}.", "success")
        return redirect(url_for("main.dashboard"))

    return render_template("login.html", has_users=has_users, username="")


@bp.route("/logout", methods=["POST", "GET"])
def logout():
    session.clear()
    flash("You have been signed out.", "info")
    return redirect(url_for("main.login"))


@bp.route("/dashboard")
@login_required
def dashboard():
    storage = _storage()
    expiry_days = _expiry_days()
    medicines = storage.list_medicines(expiry_warning_days=expiry_days)

    low_stock_items = [m for m in medicines if m["is_low_stock"]]
    out_of_stock_items = [m for m in medicines if m["stock_status"] == "out_of_stock"]
    expiring_items = [
        m for m in medicines if m["expiry_status"] in ("expired", "expiring_soon")
    ]
    expired_items = [m for m in medicines if m["expiry_status"] == "expired"]
    total_units = sum(int(m.get("quantity", 0)) for m in medicines)
    recent_alerts = storage.list_alerts(limit=5)

    stats = {
        "total_medicines": len(medicines),
        "total_units": total_units,
        "low_stock_count": len(low_stock_items),
        "out_of_stock_count": len(out_of_stock_items),
        "expiring_count": len(expiring_items),
        "expired_count": len(expired_items),
    }

    return render_template(
        "dashboard.html",
        stats=stats,
        low_stock_items=low_stock_items,
        expiring_items=expiring_items,
        recent_alerts=recent_alerts,
        expiry_warning_days=expiry_days,
    )


@bp.route("/medicines")
@login_required
def medicines():
    storage = _storage()
    expiry_days = _expiry_days()

    search = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    status = request.args.get("status", "").strip()

    all_medicines = storage.list_medicines(expiry_warning_days=expiry_days)
    categories = sorted(
        {m.get("category", "") for m in all_medicines if m.get("category")}
    )

    filtered = storage.list_medicines(
        search=search,
        category=category,
        status=status,
        expiry_warning_days=expiry_days,
    )

    return render_template(
        "medicines.html",
        medicines=filtered,
        categories=categories,
        search=search,
        selected_category=category,
        selected_status=status,
        total_count=len(all_medicines),
    )


@bp.route("/medicines/new", methods=["GET", "POST"])
@login_required
@role_required("admin", "pharmacist")
def create_medicine():
    if request.method == "POST":
        parsed, errors = _validate_medicine_form(request.form)
        if errors or parsed is None:
            for err in errors:
                flash(err, "danger")
            return render_template(
                "medicine_form.html",
                mode="create",
                medicine=request.form,
            )

        parsed["updated_by"] = g.current_user["username"]
        created = _storage().create_medicine(parsed)
        alert = _notifier().check_and_notify(created, triggered_by=g.current_user["username"])

        flash(f"Added '{created['name']}' to inventory.", "success")
        if alert:
            flash(
                f"Low-stock alert triggered for '{created['name']}' "
                f"({created['quantity']} < {created['threshold']}).",
                "warning",
            )
        return redirect(url_for("main.medicines"))

    return render_template("medicine_form.html", mode="create", medicine={})


@bp.route("/medicines/<medicine_id>/edit", methods=["GET", "POST"])
@login_required
@role_required("admin", "pharmacist")
def edit_medicine(medicine_id: str):
    storage = _storage()
    medicine = storage.get_medicine(medicine_id, expiry_warning_days=_expiry_days())
    if medicine is None:
        flash("Medicine record not found.", "danger")
        return redirect(url_for("main.medicines"))

    if request.method == "POST":
        parsed, errors = _validate_medicine_form(request.form)
        if errors or parsed is None:
            for err in errors:
                flash(err, "danger")
            return render_template(
                "medicine_form.html",
                mode="edit",
                medicine=dict(request.form, medicine_id=medicine_id),
            )

        parsed["updated_by"] = g.current_user["username"]
        updated = storage.update_medicine(medicine_id, parsed)
        if updated is None:
            flash("Medicine record no longer exists.", "danger")
            return redirect(url_for("main.medicines"))

        alert = _notifier().check_and_notify(updated, triggered_by=g.current_user["username"])
        flash(f"Updated '{updated['name']}'.", "success")
        if alert:
            flash(
                f"Low-stock alert triggered for '{updated['name']}' "
                f"({updated['quantity']} < {updated['threshold']}).",
                "warning",
            )
        return redirect(url_for("main.medicines"))

    return render_template("medicine_form.html", mode="edit", medicine=medicine)


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    storage = _storage()
    user = storage.get_user_by_id(g.current_user["user_id"])
    if user is None:
        session.clear()
        flash("Your account could not be found. Please sign in again.", "danger")
        return redirect(url_for("main.login"))

    if request.method == "POST":
        full_name = (request.form.get("full_name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        errors = []
        if not full_name or len(full_name) > 100:
            errors.append("Enter a name with 1 to 100 characters.")
        if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            errors.append("Enter a valid email address.")

        if errors:
            for error in errors:
                flash(error, "danger")
            return render_template(
                "profile.html", profile_user=dict(user, full_name=full_name, email=email)
            )

        try:
            updated_user = storage.update_user_profile(user["user_id"], full_name, email)
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template(
                "profile.html", profile_user=dict(user, full_name=full_name, email=email)
            )
        if updated_user is None:
            flash("Your profile could not be updated. Please sign in again.", "danger")
            return redirect(url_for("main.login"))

        flash("Profile details saved.", "success")
        return redirect(url_for("main.profile"))

    return render_template("profile.html", profile_user=user)


def _report_data() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    medicines = _storage().list_medicines(expiry_warning_days=_expiry_days())
    stock_value = sum(
        (_price_decimal(medicine.get("price", 0)) * int(medicine.get("quantity", 0))
         for medicine in medicines),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    summary = {
        "medicine_count": len(medicines),
        "total_units": sum(int(medicine.get("quantity", 0)) for medicine in medicines),
        "low_stock_count": sum(bool(medicine.get("is_low_stock")) for medicine in medicines),
        "expired_count": sum(medicine.get("expiry_status") == "expired" for medicine in medicines),
        "expiring_count": sum(
            medicine.get("expiry_status") in ("expired", "expiring_soon")
            for medicine in medicines
        ),
        "inventory_value": stock_value,
    }
    return medicines, summary


@bp.route("/reports")
@login_required
def reports():
    medicines, summary = _report_data()
    return render_template("reports.html", medicines=medicines, summary=summary)


@bp.route("/reports/export.csv")
@login_required
def export_report():
    medicines, _summary = _report_data()
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow((
        "Medicine", "Category", "Batch", "Quantity", "Unit", "Price per unit (INR)",
        "Stock value (INR)", "Expiry date", "Stock status", "Expiry status",
    ))

    def safe_csv_text(value: Any) -> str:
        text = str(value or "")
        return f"'{text}" if text[:1] in ("=", "+", "-", "@") else text

    for medicine in medicines:
        price = _price_decimal(medicine.get("price", 0))
        quantity = int(medicine.get("quantity", 0))
        writer.writerow((
            safe_csv_text(medicine.get("name", "")), safe_csv_text(medicine.get("category", "")),
            safe_csv_text(medicine.get("batch_number", "")),
            quantity, safe_csv_text(medicine.get("unit", "Units")), f"{price:.2f}", f"{price * quantity:.2f}",
            safe_csv_text(medicine.get("expiry_date", "")), safe_csv_text(medicine.get("stock_status", "unknown")),
            safe_csv_text(medicine.get("expiry_status", "unknown")),
        ))
    response = make_response("\ufeff" + output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=medistock-inventory-report.csv"
    return response


@bp.route("/medicines/<medicine_id>/adjust", methods=["POST"])
@login_required
@role_required("admin", "pharmacist")
def adjust_stock(medicine_id: str):
    storage = _storage()
    medicine = storage.get_medicine(medicine_id)
    if medicine is None:
        flash("Medicine record not found.", "danger")
        return redirect(url_for("main.medicines"))

    try:
        delta = int(request.form.get("delta", "0"))
    except ValueError:
        flash("Stock adjustment must be a whole number.", "danger")
        return redirect(url_for("main.medicines"))

    new_qty = max(0, int(medicine["quantity"]) + delta)
    updated = storage.update_medicine(
        medicine_id,
        {
            "quantity": new_qty,
            "updated_by": g.current_user["username"],
        },
    )
    if updated:
        flash(
            f"Adjusted '{updated['name']}' stock to {updated['quantity']} {updated.get('unit', 'Units')}.",
            "success",
        )
        alert = _notifier().check_and_notify(updated, triggered_by=g.current_user["username"])
        if alert:
            flash(
                f"Low-stock alert sent for '{updated['name']}' "
                f"({updated['quantity']} < {updated['threshold']}).",
                "warning",
            )
    return redirect(url_for("main.medicines"))


@bp.route("/medicines/<medicine_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_medicine(medicine_id: str):
    storage = _storage()
    medicine = storage.get_medicine(medicine_id)
    if medicine and storage.delete_medicine(medicine_id):
        flash(f"Deleted '{medicine['name']}' from inventory.", "info")
    else:
        flash("Medicine record not found.", "danger")
    return redirect(url_for("main.medicines"))


@bp.route("/medicines/seed", methods=["POST"])
@login_required
@role_required("admin")
def seed_medicines():
    storage = _storage()
    count = seed_sample_medicines(storage, updated_by=g.current_user["username"])
    if count > 0:
        alerts = _notifier().scan_all_low_stock(
            expiry_warning_days=_expiry_days(),
            triggered_by=g.current_user["username"],
        )
        flash(
            f"Loaded {count} sample medicine records and generated {len(alerts)} low-stock alert(s).",
            "success",
        )
    else:
        flash("Inventory already contains records; sample data was not added.", "info")
    return redirect(url_for("main.dashboard"))


@bp.route("/alerts")
@login_required
def alerts():
    storage = _storage()
    expiry_days = _expiry_days()
    alert_logs = storage.list_alerts(limit=100)
    low_stock_items = storage.list_medicines(status="low", expiry_warning_days=expiry_days)
    return render_template(
        "alerts.html",
        alerts=alert_logs,
        low_stock_items=low_stock_items,
    )


@bp.route("/alerts/scan", methods=["POST"])
@login_required
@role_required("admin", "pharmacist")
def scan_alerts():
    triggered = _notifier().scan_all_low_stock(
        expiry_warning_days=_expiry_days(),
        triggered_by=g.current_user["username"],
    )
    if triggered:
        flash(
            f"Stock monitor scan complete: {len(triggered)} low-stock notification(s) dispatched.",
            "warning",
        )
    else:
        flash("Stock monitor scan complete: all medicines are above threshold.", "success")
    return redirect(url_for("main.alerts"))


@bp.route("/users", methods=["GET", "POST"])
@login_required
@role_required("admin")
def manage_users():
    storage = _storage()

    if request.method == "POST":
        target_user_id = request.form.get("user_id", "")
        new_role = (request.form.get("role") or "").strip().lower()
        if new_role not in VALID_ROLES:
            flash("Invalid role specified.", "danger")
            return redirect(url_for("main.manage_users"))

        target_user = storage.get_user_by_id(target_user_id)
        if not target_user:
            flash("User not found.", "danger")
            return redirect(url_for("main.manage_users"))

        if (
            target_user["user_id"] == g.current_user["user_id"]
            and new_role != "admin"
        ):
            admin_count = sum(1 for u in storage.list_users() if u.get("role") == "admin")
            if admin_count <= 1:
                flash("Cannot remove admin role from the sole remaining administrator.", "danger")
                return redirect(url_for("main.manage_users"))

        storage.update_user_role(target_user_id, new_role)
        flash(f"Updated role for {target_user['username']} to '{new_role}'.", "success")
        return redirect(url_for("main.manage_users"))

    users = storage.list_users()
    return render_template("users.html", users=users, valid_roles=VALID_ROLES)
