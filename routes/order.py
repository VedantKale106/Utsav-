import os
from urllib.parse import urlencode
from flask import Blueprint, request, jsonify
from datetime import date as date_class, datetime, timedelta, timezone
from bson import ObjectId
from db import get_db
from booking_lifecycle import (
    expire_pending_requests,
    find_booking_conflict,
    normalize_phone,
    release_slot,
    request_expiry,
    reserve_slot,
)
from site_settings import (
    calculate_package_estimate,
    conflicting_slot_keys,
    get_site_settings,
    packages_by_key,
    slots_by_key,
)

order_bp = Blueprint("order", __name__)

@order_bp.route("/create-booking-request", methods=["POST"])
def create_booking_request():
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Invalid JSON body."}), 400

    name = data.get("name", "").strip()
    phone = data.get("phone", "").strip()
    date_str = data.get("date", "").strip()
    slot = data.get("slot", "").lower().strip()
    event_type = data.get("event_type", "").strip()
    package_key = str(data.get("package") or "").lower().strip()
    raw_guest_count = data.get("guest_count")
    consent = data.get("consent") is True

    # --- Validate required fields ---
    if not all([name, phone, date_str, slot, event_type]) or not consent:
        return jsonify({"error": "All fields (name, phone, date, slot, event_type) are required."}), 400

    if len(name) > 100 or len(event_type) > 80:
        return jsonify({"error": "Name or event type is too long."}), 400

    phone = normalize_phone(phone)
    if len(phone) != 10 or not phone.isdigit() or phone[0] not in "6789":
        return jsonify({"error": "Enter a valid Indian mobile number."}), 400

    settings = get_site_settings()
    slot_settings = slots_by_key(settings)
    if slot not in slot_settings:
        return jsonify({"error": "Invalid slot selected."}), 400

    try:
        booking_date = date_class.fromisoformat(date_str)
    except ValueError:
        return jsonify({"error": "Invalid date format."}), 400

    bookings_start = date_class.fromisoformat(settings.get("bookings_start_date", "2026-12-15"))
    min_date = max(date_class.today(), bookings_start)
    if booking_date < min_date:
        return jsonify({"error": f"Bookings start from {min_date.strftime('%d %B %Y')}."}), 400

    # --- Validate optional Celebration Package & 8-day advance notice ---
    selected_package = None
    package_estimate = None
    if package_key:
        pkg_settings = packages_by_key(settings)
        if package_key not in pkg_settings:
            return jsonify({"error": "Invalid package selected."}), 400
        selected_package = pkg_settings[package_key]

        advance_days = int(settings.get("package_advance_days", 8))
        package_min_date = max(min_date, date_class.today() + timedelta(days=advance_days))
        if booking_date < package_min_date:
            return jsonify({
                "error": (
                    f"Celebration packages require booking or informing at least {advance_days} days earlier. "
                    f"Earliest eligible date: {package_min_date.strftime('%d %B %Y')}."
                )
            }), 400

        try:
            guest_count = int(raw_guest_count)
        except (TypeError, ValueError):
            return jsonify({"error": "Please enter a valid number of guests (1 to 150)."}), 400
        if guest_count < 1 or guest_count > 150:
            return jsonify({"error": "Guest count must be between 1 and 150."}), 400

        package_estimate = calculate_package_estimate(selected_package, guest_count, settings)

    # --- Re-check availability (atomic guard before creating request) ---
    try:
        db = get_db()
        expire_pending_requests(db)
        conflicts = conflicting_slot_keys(slot, settings)
        conflict = find_booking_conflict(db, date_str, slot, conflicts)

        if conflict:
            return jsonify({"error": "This slot was just booked by someone else. Please choose a different slot or date."}), 409

        if date_str in settings.get("blackout_dates", []):
            return jsonify({"error": "This date is unavailable. Please choose another date."}), 409

        duplicate = db["booking_requests"].find_one({
            "phone_normalized": phone,
            "date": date_str,
            "slot": slot,
            "status": {"$in": ["pending", "accepted"]},
        })
        if duplicate:
            return jsonify({"error": "You already have an active request for this date and slot."}), 409

    except Exception:
        return jsonify({"error": "Database error. Please try again."}), 500

    # --- Create Booking Request ---
    try:
        booking_requests = db["booking_requests"]
        selected_slot = slot_settings[slot]

        request_id = ObjectId()
        request_doc = {
            "_id": request_id,
            "name": name,
            "phone": phone,
            "phone_normalized": phone,
            "date": date_str,
            "slot": slot,
            "slot_label": selected_slot["label"],
            "slot_time": selected_slot["time"],
            "price": selected_slot["price"],
            "event_type": event_type,
            "status": "pending",
            "expires_at": request_expiry(settings.get("pending_request_expiry_hours", 48)),
            "status_updated_at": datetime.now(timezone.utc),
            "consent_at": datetime.now(timezone.utc),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        if selected_package and package_estimate:
            request_doc.update({
                "package": selected_package["key"],
                "package_label": selected_package["label"],
                "guest_count": package_estimate["guest_count"],
                "package_rate_type": package_estimate["rate_type"],
                "package_unit_rate": package_estimate["unit_rate"],
                "package_hall_rent": package_estimate["hall_rent"],
                "package_decoration": package_estimate["decoration"],
                "package_estimate": package_estimate["total"],
            })
        if not reserve_slot(db, date_str, slot, str(request_id), conflicts):
            return jsonify({"error": "This slot was just requested by someone else. Please choose a different slot or date."}), 409
        try:
            booking_requests.insert_one(request_doc)
        except Exception:
            release_slot(db, date_str, slot, str(request_id))
            raise

        # WhatsApp redirect URL logic here or return success
        slot_display = f"{selected_slot['label']} ({selected_slot['time']})"
        message_lines = [
            "Hello Utsav Banquet Hall! I have sent a booking request.",
            f"Name: {name}",
            f"Phone: {phone}",
            f"Date: {date_str}",
            f"Slot: {slot_display}",
        ]
        if selected_package and package_estimate:
            message_lines.extend([
                f"Package: {selected_package['label']} ({package_estimate['guest_count']} guests)",
                f"Estimated Package Total: Rs. {package_estimate['total']:,}",
            ])
        else:
            message_lines.append(f"Rent: Rs. {selected_slot['price']:,}")
        message_lines.extend([
            f"Event: {event_type}",
            "Please confirm my booking.",
        ])
        whatsapp_message = "\n".join(message_lines)
        whatsapp_number = os.getenv("WHATSAPP_NUMBER", "")
        whatsapp_url = ""
        if whatsapp_number.isdigit():
            whatsapp_url = f"https://wa.me/{whatsapp_number}?{urlencode({'text': whatsapp_message})}"
        
        return jsonify({"success": True, "whatsapp_url": whatsapp_url})
    except Exception:
        return jsonify({"error": "Failed to create request. Please try again."}), 500

