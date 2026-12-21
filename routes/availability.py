from flask import Blueprint, request, jsonify
from datetime import date as date_class, timedelta
from db import get_db
from booking_lifecycle import expire_pending_requests, find_booking_conflict, has_reservation
from site_settings import conflicting_slot_keys, get_site_settings, packages_by_key, slots_by_key

availability_bp = Blueprint("availability", __name__)

@availability_bp.route("/check-availability", methods=["POST"])
def check_availability():
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Invalid JSON body."}), 400

    slot = data.get("slot", "").lower().strip()
    date_str = data.get("date", "").strip()
    package_key = data.get("package", "").lower().strip()

    settings = get_site_settings()
    slot_settings = slots_by_key(settings)
    if slot not in slot_settings:
        return jsonify({"error": "Invalid slot selected."}), 400

    if package_key and package_key not in packages_by_key(settings):
        return jsonify({"error": "Invalid package selected."}), 400

    if not date_str:
        return jsonify({"error": "Date is required."}), 400

    try:
        booking_date = date_class.fromisoformat(date_str)
    except ValueError:
        return jsonify({"error": "Invalid date format. Use YYYY-MM-DD."}), 400

    bookings_start = date_class.fromisoformat(settings.get("bookings_start_date", "2026-12-15"))
    min_date = max(date_class.today(), bookings_start)
    if booking_date < min_date:
        return jsonify({"error": f"Bookings start from {min_date.strftime('%d %B %Y')}."}), 400

    if package_key:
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
        db = get_db()
        expire_pending_requests(db)
        conflicts = conflicting_slot_keys(slot, settings)
        reservation_conflict = has_reservation(db, date_str, slot, conflicts)
        if date_str in settings.get("blackout_dates", []):
            return jsonify({"available": False, "message": "This date is unavailable."})

        conflict = find_booking_conflict(db, date_str, slot, conflicts)

        if conflict or reservation_conflict:
            return jsonify({"available": False, "message": "This slot is already booked."})

        selected = slot_settings[slot]
        return jsonify({
            "available": True,
            "price": selected["price"],
            "label": selected["label"],
            "time": selected["time"],
        })

    except Exception as e:
        return jsonify({"error": "Database error. Please try again later."}), 500
