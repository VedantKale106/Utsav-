from copy import deepcopy
import os
from datetime import date as date_class, datetime, timezone
from urllib.parse import urlencode
from hmac import compare_digest
from flask import Blueprint, request, jsonify, render_template, redirect, url_for, session
from db import get_db
from bson.objectid import ObjectId
from bson.errors import InvalidId
from werkzeug.security import check_password_hash, generate_password_hash
from booking_lifecycle import (
    expire_pending_requests,
    find_booking_conflict,
    has_reservation,
    release_slot,
    reservation_owned,
    reserve_slot,
    utc_now,
)
from site_settings import (
    DEFAULT_SETTINGS,
    conflicting_slot_keys,
    format_time_range,
    get_site_settings,
    minutes_to_24h,
    parse_time_to_minutes,
    save_slots,
    slots_by_key,
    slugify_slot_key,
)

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
LOGIN_FAILURES = {}


def get_object_id(value):
    try:
        return ObjectId(value)
    except (InvalidId, TypeError):
        return None


def audit(db, action, booking_id=None, details=None):
    db["audit_logs"].insert_one({
        "action": action,
        "admin": session.get("admin_username", "unknown"),
        "booking_id": str(booking_id) if booking_id else None,
        "details": details or {},
        "created_at": utc_now(),
    })


def customer_whatsapp_url(booking_request, status_message="declined", reason=""):
    customer_phone = "".join(character for character in booking_request.get("phone", "") if character.isdigit())
    if len(customer_phone) == 10:
        customer_phone = "91" + customer_phone
    if len(customer_phone) < 10:
        return ""

    site = get_site_settings()
    admin_phone = site.get("phone", "")
    slot_key = booking_request.get("slot", "")
    slot_info = slots_by_key(site, include_inactive=True).get(slot_key, {})
    slot_label = booking_request.get("slot_label") or slot_info.get("label") or slot_key.replace("_", " ")
    slot_time = booking_request.get("slot_time") or slot_info.get("time", "")
    slot_display = f"{slot_label} ({slot_time})" if slot_time else slot_label
    if status_message == "accepted":
        outcome = "has been accepted"
        next_step = "Our team will contact you shortly with the next steps."
    elif status_message == "declined":
        outcome = "has been declined"
        next_step = "Please contact us if you would like to choose another date or slot."
    else:
        outcome = "has been cancelled"
        next_step = "Please contact us if you have questions about this cancellation."
    message_lines = [
        f"Hello {booking_request.get('name', '')},",
        f"This is {site.get('business_name', 'Utsav Banquet Hall')} ({admin_phone}).",
        f"Your booking for {booking_request.get('date', '')} ({slot_display}) {outcome}.",
    ]
    if booking_request.get("package_label") or booking_request.get("package"):
        pkg_name = booking_request.get("package_label") or booking_request.get("package", "").title()
        guests = booking_request.get("guest_count")
        est = booking_request.get("package_estimate")
        pkg_line = f"Package: {pkg_name}" + (f" ({guests} guests)" if guests else "")
        if est:
            pkg_line += f" - Est. Rs. {int(est):,}"
        message_lines.append(pkg_line)
    if reason:
        message_lines.append(f"Reason: {reason}")
    message_lines.append(next_step)
    message = "\n".join(message_lines)
    return f"https://wa.me/{customer_phone}?{urlencode({'text': message})}"


def customer_call_url(booking_request):
    customer_phone = "".join(character for character in booking_request.get("phone", "") if character.isdigit())
    return f"tel:{customer_phone}" if customer_phone else ""


def format_booking_date(value):
    try:
        formatted = date_class.fromisoformat(str(value)[:10]).strftime("%d %B %Y")
        return formatted.lstrip("0")
    except (TypeError, ValueError):
        return str(value or "")


def booking_request_expired(value):
    if not value:
        return False
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return True
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value <= utc_now()


def admin_password_is_valid(password):
    try:
        credentials = get_db()["admin_credentials"].find_one({"_id": "main"})
    except Exception:
        credentials = None
    if credentials and credentials.get("password_hash"):
        return check_password_hash(credentials["password_hash"], password or "")
    stored_hash = os.getenv("ADMIN_PASSWORD_HASH", "")
    if stored_hash:
        return check_password_hash(stored_hash, password or "")
    return bool(ADMIN_PASSWORD) and compare_digest(password or "", ADMIN_PASSWORD)

@admin_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        client_ip = request.remote_addr or "unknown"
        now = datetime.now(timezone.utc).timestamp()
        failures = [stamp for stamp in LOGIN_FAILURES.get(client_ip, []) if now - stamp < 900]
        if len(failures) >= 5:
            return render_template("admin_login.html", error="Too many attempts. Try again in 15 minutes."), 429
        username = request.form.get("username")
        password = request.form.get("password")
        if (ADMIN_USERNAME and (ADMIN_PASSWORD or os.getenv("ADMIN_PASSWORD_HASH")) and
                compare_digest(username or "", ADMIN_USERNAME) and admin_password_is_valid(password)):
            LOGIN_FAILURES.pop(client_ip, None)
            session.clear()
            session["csrf_token"] = __import__("secrets").token_urlsafe(32)
            session["admin_logged_in"] = True
            session["admin_username"] = username
            session.permanent = True
            return redirect(url_for("admin.dashboard"))
        failures.append(now)
        LOGIN_FAILURES[client_ip] = failures
        return render_template("admin_login.html", error="Invalid credentials")
    return render_template("admin_login.html")

@admin_bp.route("/logout", methods=["POST"])
def logout():
    session.pop("admin_logged_in", None)
    return redirect(url_for("admin.login"))


@admin_bp.route("/change-password", methods=["GET", "POST"])
def change_password():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))
    if request.method == "POST":
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")
        if not admin_password_is_valid(current_password):
            return render_template("admin_password.html", error="Current password is incorrect.")
        if len(new_password) < 12 or new_password != confirm_password:
            return render_template("admin_password.html", error="New passwords must match and be at least 12 characters.")
        db = get_db()
        db["admin_credentials"].replace_one(
            {"_id": "main"},
            {"_id": "main", "password_hash": generate_password_hash(new_password), "updated_at": utc_now()},
            upsert=True,
        )
        audit(db, "admin_password_changed", details={})
        return render_template("admin_password.html", saved=True)
    return render_template("admin_password.html")

@admin_bp.route("/")
def dashboard():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))
    
    db = get_db()
    expire_pending_requests(db)
    requests = list(db["booking_requests"].find({"status": "pending"}).sort("date", 1))
    bookings = list(db["bookings"].find().sort("date", -1))
    slot_lookup = slots_by_key(get_site_settings(), include_inactive=True)
    slot_labels = {
        key: (f"{info['label']} ({info['time']})" if info.get("time") else info.get("label", key))
        for key, info in slot_lookup.items()
    }

    def event_slot_meta(doc):
        key = doc.get("slot", "")
        info = slot_lookup.get(key, {})
        label = doc.get("slot_label") or info.get("label") or key.replace("_", " ").title()
        time_str = doc.get("slot_time") or info.get("time", "")
        return {
            "slot_label": f"{label} ({time_str})" if time_str else label,
            "slot_short": label,
            "price": doc.get("price") if doc.get("price") is not None else info.get("price"),
            "package_label": doc.get("package_label") or (doc.get("package", "").title() if doc.get("package") else ""),
            "guest_count": doc.get("guest_count"),
            "package_estimate": doc.get("package_estimate"),
        }

    calendar_events = []
    for booking in bookings:
        meta = event_slot_meta(booking)
        calendar_events.append({
            "id": str(booking.get("_id", "")),
            "name": booking.get("name", ""),
            "phone": booking.get("phone", ""),
            "date": str(booking.get("date", ""))[:10],
            "slot": booking.get("slot", ""),
            **meta,
            "event_type": booking.get("event_type", ""),
            "status": booking.get("status", "confirmed"),
            "call_url": customer_call_url(booking),
            "whatsapp_url": customer_whatsapp_url(booking, "accepted"),
        })
    for req in requests:
        meta = event_slot_meta(req)
        calendar_events.append({
            "id": str(req.get("_id", "")),
            "name": req.get("name", ""),
            "phone": req.get("phone", ""),
            "date": str(req.get("date", ""))[:10],
            "slot": req.get("slot", ""),
            **meta,
            "event_type": req.get("event_type", ""),
            "status": "pending",
            "call_url": customer_call_url(req),
            "whatsapp_url": customer_whatsapp_url(req, "accepted"),
        })

    return render_template(
        "admin_dashboard.html",
        requests=requests,
        bookings=bookings,
        calendar_events=calendar_events,
        slot_labels=slot_labels,
        slot_lookup=slot_lookup,
        format_booking_date=format_booking_date,
        customer_call_url=customer_call_url,
        customer_whatsapp_url=customer_whatsapp_url,
    )

@admin_bp.route("/accept/<req_id>", methods=["POST"])
def accept_request(req_id):
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))
    request_id = get_object_id(req_id)
    if request_id is None:
        return redirect(url_for("admin.dashboard", error="Invalid request ID."))

    try:
        db = get_db()
        expire_pending_requests(db)
        req = db["booking_requests"].find_one({"_id": request_id, "status": "pending"})
        if not req:
            return jsonify({"error": "Request not found"}), 404

        date_str = req.get("date", "")
        slot = req.get("slot", "")
        settings = get_site_settings()
        conflicts = conflicting_slot_keys(slot, settings)
        conflict = find_booking_conflict(db, date_str, slot, conflicts)
        if conflict:
            return redirect(url_for("admin.dashboard", error="This slot is already booked."))

        if booking_request_expired(req.get("expires_at")):
            db["booking_requests"].update_one(
                {"_id": request_id},
                {"$set": {"status": "expired", "status_updated_at": utc_now()}},
            )
            release_slot(db, date_str, slot, str(request_id))
            return redirect(url_for("admin.dashboard", error="This request has expired."))

        owns_reservation = reservation_owned(db, date_str, slot, str(request_id))
        if has_reservation(db, date_str, slot, conflicts) and not owns_reservation:
            return redirect(url_for("admin.dashboard", error="This slot is no longer available."))
        if not owns_reservation and not reserve_slot(db, date_str, slot, str(request_id), conflicts):
            return redirect(url_for("admin.dashboard", error="This slot is no longer available."))

        claimed = db["booking_requests"].update_one(
            {"_id": request_id, "status": "pending"},
            {"$set": {"status": "accepted", "status_updated_at": utc_now()}},
        )
        if claimed.modified_count != 1:
            release_slot(db, date_str, slot, str(request_id))
            return redirect(url_for("admin.dashboard", error="This request was already processed."))

        slot_info = slots_by_key(settings, include_inactive=True).get(slot, {})
        booking_doc = {
            "name": req.get("name", ""),
            "phone": req.get("phone", ""),
            "date": date_str,
            "slot": slot,
            "slot_label": req.get("slot_label") or slot_info.get("label", slot.replace("_", " ").title()),
            "slot_time": req.get("slot_time") or slot_info.get("time", ""),
            "price": req.get("price") if req.get("price") is not None else slot_info.get("price"),
            "event_type": req.get("event_type", ""),
            "status": "confirmed",
            "created_at": req.get("created_at", utc_now().isoformat()),
            "request_id": str(request_id),
        }
        for pkg_field in (
            "package",
            "package_label",
            "guest_count",
            "package_rate_type",
            "package_unit_rate",
            "package_hall_rent",
            "package_decoration",
            "package_estimate",
        ):
            if pkg_field in req:
                booking_doc[pkg_field] = req.get(pkg_field)
        try:
            db["bookings"].insert_one(booking_doc)
        except Exception:
            db["booking_requests"].update_one({"_id": request_id}, {"$set": {"status": "pending"}})
            release_slot(db, date_str, slot, str(request_id))
            return redirect(url_for("admin.dashboard", error="Could not approve this request."))

        try:
            audit(db, "booking_approved", request_id, {"date": date_str, "slot": slot})
        except Exception:
            pass
        notify_url = customer_whatsapp_url(req, "accepted")
        call_url = f"tel:{req.get('phone', '')}"
        return redirect(url_for(
            "admin.dashboard",
            msg="Booking approved.",
            notify_url=notify_url,
            call_url=call_url,
        ))
    except Exception:
        return redirect(url_for("admin.dashboard", error="Could not approve this request. Please try again."))

@admin_bp.route("/reject/<req_id>", methods=["POST"])
def reject_request(req_id):
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))
        
    db = get_db()
    request_id = get_object_id(req_id)
    if request_id is None:
        return redirect(url_for("admin.dashboard", error="Invalid request ID."))
    booking_request = db["booking_requests"].find_one({"_id": request_id, "status": "pending"})
    if not booking_request:
        return redirect(url_for("admin.dashboard", error="Request not found."))
    reason = request.form.get("reason", "").strip()[:300]
    if not reason:
        return redirect(url_for("admin.dashboard", error="A decline reason is required."))
    db["booking_requests"].update_one(
        {"_id": request_id},
        {"$set": {"status": "rejected", "reason": reason, "status_updated_at": utc_now()}}
    )
    release_slot(db, booking_request.get("date", ""), booking_request.get("slot", ""), str(request_id))
    audit(db, "request_declined", request_id, {"reason": reason})
    notify_url = customer_whatsapp_url(booking_request, reason=reason)
    if notify_url:
        return redirect(url_for("admin.dashboard", msg="Request declined.", notify_url=notify_url))
    return redirect(url_for("admin.dashboard", error="Request declined, but the customer phone number is invalid."))

@admin_bp.route("/delete-booking/<booking_id>", methods=["POST"])
def delete_booking(booking_id):
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))
        
    db = get_db()
    booking_object_id = get_object_id(booking_id)
    if booking_object_id is None:
        return redirect(url_for("admin.dashboard", error="Invalid booking ID."))
    booking = db["bookings"].find_one({"_id": booking_object_id})
    if not booking:
        return redirect(url_for("admin.dashboard", error="Booking not found"))

    request_id = booking.get("request_id")
    reason = request.form.get("reason", "").strip()[:300]
    if not reason:
        return redirect(url_for("admin.dashboard", error="A cancellation reason is required."))
    if request_id:
        try:
            db["booking_requests"].update_one(
                {"_id": get_object_id(request_id)},
                {"$set": {"status": "cancelled", "reason": reason, "status_updated_at": utc_now()}},
            )
        except Exception:
            pass
    else:
        # Backfill a rejected entry for legacy confirmed bookings without request_id.
        db["booking_requests"].insert_one(
            {
                "name": booking.get("name", ""),
                "phone": booking.get("phone", ""),
                "date": booking.get("date", ""),
                "slot": booking.get("slot", ""),
                "event_type": booking.get("event_type", ""),
                "status": "cancelled",
                "reason": reason,
                "created_at": booking.get("created_at"),
            }
        )

    release_slot(db, booking.get("date", ""), booking.get("slot", ""), request_id)
    audit(db, "booking_cancelled", booking_object_id, {"reason": reason})
    notify_url = customer_whatsapp_url(booking, "cancelled", reason)
    db["bookings"].delete_one({"_id": booking_object_id})
    if notify_url:
        return redirect(url_for("admin.dashboard", msg="Booking deleted.", notify_url=notify_url))
    return redirect(url_for("admin.dashboard", error="Booking deleted, but the customer phone number is invalid."))


@admin_bp.route("/complete-booking/<booking_id>", methods=["POST"])
def complete_booking(booking_id):
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))
    booking_object_id = get_object_id(booking_id)
    if booking_object_id is None:
        return redirect(url_for("admin.dashboard", error="Invalid booking ID."))
    db = get_db()
    result = db["bookings"].update_one(
        {"_id": booking_object_id, "status": "confirmed"},
        {"$set": {"status": "completed", "completed_at": utc_now()}},
    )
    if result.modified_count != 1:
        return redirect(url_for("admin.dashboard", error="Booking is already completed or unavailable."))
    audit(db, "booking_completed", booking_object_id, {})
    request_id = db["bookings"].find_one({"_id": booking_object_id}).get("request_id")
    if request_id:
        db["booking_requests"].update_one({"_id": get_object_id(request_id)}, {"$set": {"status": "completed"}})
    return redirect(url_for("admin.dashboard", msg="Booking marked as completed."))

@admin_bp.route("/rejected")
def rejected():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))
    
    db = get_db()
    requests = list(db["booking_requests"].find({"status": {"$in": ["rejected", "cancelled", "expired"]}}).sort("date", -1))
    return render_template("admin_rejected.html", requests=requests)


def _parse_slot_form(key, label, start_raw, end_raw, price_raw, description, featured, active):
    label = (label or "").strip()[:40]
    if not label:
        return None, "Every slot must have a slot name."

    start_m = parse_time_to_minutes(start_raw)
    end_m = parse_time_to_minutes(end_raw)
    if start_m is None or end_m is None:
        return None, f"Choose valid start and end times for '{label}'."
    if start_m >= end_m:
        return None, f"End time must be after start time for '{label}'."

    try:
        price = int(price_raw)
    except (TypeError, ValueError):
        price = 0
    if not 0 < price <= 10000000:
        return None, f"Price for '{label}' must be between Rs. 1 and Rs. 1,00,00,000."

    start_24 = minutes_to_24h(start_m)
    end_24 = minutes_to_24h(end_m)
    return {
        "key": key,
        "label": label,
        "start_time": start_24,
        "end_time": end_24,
        "time": format_time_range(start_24, end_24),
        "price": price,
        "description": (description or "").strip()[:240],
        "featured": bool(featured),
        "active": bool(active),
    }, None


def _locked_slot_keys(db):
    active_booking_slots = set(db["bookings"].distinct("slot", {"status": "confirmed"}))
    pending_request_slots = set(db["booking_requests"].distinct("slot", {"status": "pending"}))
    return active_booking_slots | pending_request_slots


@admin_bp.route("/slots")
def slots():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))

    settings = get_site_settings()
    try:
        locked = _locked_slot_keys(get_db())
    except Exception:
        locked = set()
    return render_template(
        "admin_slots.html",
        slots=settings.get("slots", []),
        locked_slots=locked,
    )


@admin_bp.route("/slots/save", methods=["POST"])
def save_slots_route():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))

    settings = get_site_settings()
    current_slots = settings.get("slots", [])
    updated_slots = []

    for item in current_slots:
        key = item["key"]
        parsed, error = _parse_slot_form(
            key=key,
            label=request.form.get(f"slot_label_{key}", ""),
            start_raw=request.form.get(f"slot_start_{key}", ""),
            end_raw=request.form.get(f"slot_end_{key}", ""),
            price_raw=request.form.get(f"slot_price_{key}", "0"),
            description=request.form.get(f"slot_description_{key}", ""),
            featured=request.form.get(f"slot_featured_{key}") == "on",
            active=request.form.get(f"slot_active_{key}") == "on",
        )
        if error:
            return redirect(url_for("admin.slots", error=error))
        updated_slots.append(parsed)

    if not any(item["active"] for item in updated_slots):
        return redirect(url_for("admin.slots", error="At least one booking slot must remain active."))

    try:
        save_slots(updated_slots)
        audit(
            get_db(),
            "slots_updated",
            details={"slots": [{"key": s["key"], "time": s["time"], "price": s["price"], "active": s["active"]} for s in updated_slots]},
        )
    except Exception:
        return redirect(url_for("admin.slots", error="Could not save slots to MongoDB. Please try again."))

    return redirect(url_for("admin.slots", msg="Slots and pricing updated in MongoDB."))


@admin_bp.route("/slots/add", methods=["POST"])
def add_slot():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))

    settings = get_site_settings()
    current_slots = list(settings.get("slots", []))
    new_key = slugify_slot_key(
        request.form.get("label", ""),
        [item["key"] for item in current_slots],
    )
    parsed, error = _parse_slot_form(
        key=new_key,
        label=request.form.get("label", ""),
        start_raw=request.form.get("start_time", ""),
        end_raw=request.form.get("end_time", ""),
        price_raw=request.form.get("price", "0"),
        description=request.form.get("description", ""),
        featured=request.form.get("featured") == "on",
        active=request.form.get("active") == "on",
    )
    if error:
        return redirect(url_for("admin.slots", error=error))

    current_slots.append(parsed)
    try:
        save_slots(current_slots)
        audit(
            get_db(),
            "slot_added",
            details={"key": parsed["key"], "label": parsed["label"], "time": parsed["time"], "price": parsed["price"]},
        )
    except Exception:
        return redirect(url_for("admin.slots", error="Could not add slot to MongoDB. Please try again."))

    return redirect(url_for("admin.slots", msg=f"Added slot '{parsed['label']}' ({parsed['time']})."))


@admin_bp.route("/slots/delete/<slot_key>", methods=["POST"])
def delete_slot(slot_key):
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))

    settings = get_site_settings()
    current_slots = list(settings.get("slots", []))
    target = next((item for item in current_slots if item["key"] == slot_key), None)
    if not target:
        return redirect(url_for("admin.slots", error="Slot not found."))

    remaining = [item for item in current_slots if item["key"] != slot_key]
    if not any(item.get("active", True) for item in remaining):
        return redirect(url_for("admin.slots", error="At least one active slot must remain on the website."))

    db = get_db()
    if slot_key in _locked_slot_keys(db):
        return redirect(
            url_for(
                "admin.slots",
                error=f"'{target['label']}' has confirmed bookings or pending requests. Deactivate it instead of deleting.",
            )
        )

    try:
        save_slots(remaining)
        audit(db, "slot_deleted", details={"key": slot_key, "label": target.get("label", "")})
    except Exception:
        return redirect(url_for("admin.slots", error="Could not delete slot. Please try again."))

    return redirect(url_for("admin.slots", msg=f"Deleted slot '{target['label']}'."))


@admin_bp.route("/slots/reset", methods=["POST"])
def reset_slots():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))

    try:
        save_slots(deepcopy(DEFAULT_SETTINGS["slots"]))
        audit(get_db(), "slots_reset_to_default")
    except Exception:
        return redirect(url_for("admin.slots", error="Could not restore default slots."))

    return redirect(url_for("admin.slots", msg="Restored default slots in MongoDB."))




