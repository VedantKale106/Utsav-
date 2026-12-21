import json
import re
from copy import deepcopy
from pathlib import Path

from flask import g, has_request_context

from db import get_db


SETTINGS_PATH = Path(__file__).with_name("site_settings.json")
with SETTINGS_PATH.open(encoding="utf-8") as settings_file:
    DEFAULT_SETTINGS = json.load(settings_file)

_cached_settings = None

_TIME_24_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_TIME_12_RE = re.compile(r"^(\d{1,2})(?::(\d{2}))?\s*(AM|PM)$", re.IGNORECASE)
_MARATHI_DIGITS = str.maketrans("0123456789", "०१२३४५६७८९")
_MARATHI_SLOT_LABELS = {
    "morning": "सकाळ",
    "evening": "सायंकाळ",
    "full_day": "पूर्ण दिवस",
    "afternoon": "दुपार",
    "night": "रात्र",
}


def parse_time_to_minutes(value):
    text = str(value or "").strip()
    if not text:
        return None

    match_12 = _TIME_12_RE.match(text)
    if match_12:
        hour = int(match_12.group(1))
        minute = int(match_12.group(2) or 0)
        period = match_12.group(3).upper()
        if not (1 <= hour <= 12 and 0 <= minute <= 59):
            return None
        if period == "AM":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
        return hour * 60 + minute

    match_24 = _TIME_24_RE.match(text)
    if match_24:
        hour = int(match_24.group(1))
        minute = int(match_24.group(2))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
        return hour * 60 + minute

    return None


def minutes_to_24h(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def minutes_to_12h(minutes):
    hour24 = minutes // 60
    minute = minutes % 60
    period = "AM" if hour24 < 12 else "PM"
    hour12 = hour24 % 12 or 12
    return f"{hour12}:{minute:02d} {period}"


def format_time_range(start_time, end_time):
    start_m = parse_time_to_minutes(start_time)
    end_m = parse_time_to_minutes(end_time)
    if start_m is None or end_m is None:
        return ""
    return f"{minutes_to_12h(start_m)} - {minutes_to_12h(end_m)}"


def parse_time_range(time_str):
    parts = re.split(r"\s*(?:-|–|to)\s*", str(time_str or "").strip(), maxsplit=1)
    if len(parts) != 2:
        return None, None
    return parse_time_to_minutes(parts[0]), parse_time_to_minutes(parts[1])


def to_marathi_digits(value):
    return str(value).translate(_MARATHI_DIGITS)


def format_time_marathi(minutes):
    hour24 = minutes // 60
    minute = minutes % 60
    if 4 <= hour24 < 12:
        prefix = "सकाळी"
    elif 12 <= hour24 <= 16:
        prefix = "दुपारी"
    elif 17 <= hour24 <= 19:
        prefix = "सायंकाळी"
    else:
        prefix = "रात्री"
    hour12 = hour24 % 12 or 12
    time_part = to_marathi_digits(f"{hour12}:{minute:02d}" if minute else str(hour12))
    return f"{prefix} {time_part}"


def format_slot_time_marathi(slot):
    start_m = parse_time_to_minutes(slot.get("start_time"))
    end_m = parse_time_to_minutes(slot.get("end_time"))
    if start_m is None or end_m is None:
        start_m, end_m = parse_time_range(slot.get("time"))
    if start_m is not None and end_m is not None:
        return f"{format_time_marathi(start_m)} ते {format_time_marathi(end_m)}"
    return slot.get("time", "")


def slot_label_marathi(slot):
    key = str(slot.get("key", "")).lower()
    if key in _MARATHI_SLOT_LABELS:
        return _MARATHI_SLOT_LABELS[key]
    label_key = str(slot.get("label", "")).strip().lower().replace(" ", "_")
    return _MARATHI_SLOT_LABELS.get(label_key, slot.get("label", ""))


def format_price_marathi(price):
    try:
        formatted = f"{int(price):,}"
    except (TypeError, ValueError):
        formatted = str(price)
    return f"₹{to_marathi_digits(formatted)}"


def normalize_slot(raw_slot):
    slot = deepcopy(raw_slot) if isinstance(raw_slot, dict) else {}
    start_m = parse_time_to_minutes(slot.get("start_time"))
    end_m = parse_time_to_minutes(slot.get("end_time"))
    if start_m is None or end_m is None:
        parsed_start, parsed_end = parse_time_range(slot.get("time"))
        start_m = start_m if start_m is not None else parsed_start
        end_m = end_m if end_m is not None else parsed_end

    if start_m is not None and end_m is not None:
        slot["start_time"] = minutes_to_24h(start_m)
        slot["end_time"] = minutes_to_24h(end_m)
        slot["time"] = format_time_range(slot["start_time"], slot["end_time"])
    else:
        slot.setdefault("start_time", "")
        slot.setdefault("end_time", "")
        slot["time"] = str(slot.get("time", "")).strip()

    slot["key"] = str(slot.get("key", "")).strip().lower()
    slot["label"] = str(slot.get("label", "")).strip()
    try:
        slot["price"] = int(slot.get("price", 0))
    except (TypeError, ValueError):
        slot["price"] = 0
    slot["description"] = str(slot.get("description", "")).strip()
    slot["featured"] = bool(slot.get("featured", False))
    slot["active"] = bool(slot.get("active", True))
    return slot


def normalize_settings(raw_settings):
    settings = deepcopy(DEFAULT_SETTINGS)
    if isinstance(raw_settings, dict):
        for key, value in raw_settings.items():
            if key != "_id" and key != "slots":
                settings[key] = value
        if isinstance(raw_settings.get("slots"), list) and raw_settings["slots"]:
            settings["slots"] = raw_settings["slots"]
    settings["slots"] = [normalize_slot(slot) for slot in settings.get("slots", [])]
    return settings


def slugify_slot_key(label, existing_keys=()):
    base = re.sub(r"[^a-z0-9]+", "_", str(label or "").strip().lower()).strip("_") or "slot"
    existing = set(existing_keys)
    candidate = base
    suffix = 2
    while candidate in existing:
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def _cache_request_settings(settings):
    if has_request_context():
        g._site_settings = deepcopy(settings)


def get_site_settings():
    if has_request_context() and hasattr(g, "_site_settings"):
        return deepcopy(g._site_settings)

    settings = normalize_settings(DEFAULT_SETTINGS)
    try:
        collection = get_db()["site_settings"]
        stored = collection.find_one({"_id": "main"})
        if stored is None:
            collection.update_one(
                {"_id": "main"},
                {"$setOnInsert": {"_id": "main", "slots": deepcopy(settings["slots"])}},
                upsert=True,
            )
        else:
            settings = normalize_settings(stored)
    except Exception:
        if _cached_settings is not None:
            return deepcopy(_cached_settings)

    _cache_request_settings(settings)
    return deepcopy(settings)


def save_site_settings(settings):
    global _cached_settings
    clean_settings = normalize_settings(settings)
    db = get_db()
    db["site_settings"].replace_one(
        {"_id": "main"},
        {"_id": "main", **clean_settings},
        upsert=True,
    )
    _cached_settings = deepcopy(clean_settings)
    _cache_request_settings(clean_settings)
    return deepcopy(clean_settings)


def save_slots(slots):
    current = get_site_settings()
    current["slots"] = [normalize_slot(slot) for slot in slots]
    return save_site_settings(current)


def clear_settings_cache():
    global _cached_settings
    _cached_settings = None
    if has_request_context() and hasattr(g, "_site_settings"):
        delattr(g, "_site_settings")


def active_slots(settings=None):
    settings = settings or get_site_settings()
    return [slot for slot in settings["slots"] if slot.get("active", True)]


def slots_by_key(settings=None, include_inactive=False):
    settings = settings or get_site_settings()
    slots = settings["slots"] if include_inactive else active_slots(settings)
    return {slot["key"]: slot for slot in slots}


def active_packages(settings=None):
    settings = settings or get_site_settings()
    return [pkg for pkg in settings.get("packages", []) if pkg.get("active", True)]


def packages_by_key(settings=None, include_inactive=False):
    settings = settings or get_site_settings()
    packages = settings.get("packages", []) if include_inactive else active_packages(settings)
    return {pkg["key"]: pkg for pkg in packages}


def calculate_package_estimate(package, guest_count, settings=None):
    settings = settings or get_site_settings()
    guests = int(guest_count)
    min_guests = int(package.get("min_guests_for_package", 100))
    if guests >= min_guests:
        unit_rate = int(package.get("price_per_person", 0))
        food_rate = int(package.get("food_per_plate", 0))
        extra_guests = guests - min_guests
        base_total = min_guests * unit_rate
        extra_total = extra_guests * food_rate
        total = base_total + extra_total
        return {
            "rate_type": "package",
            "guest_count": guests,
            "unit_rate": unit_rate,
            "base_guests": min_guests,
            "extra_guests": extra_guests,
            "extra_guest_rate": food_rate,
            "hall_rent": 0,
            "decoration": 0,
            "food_total": total,
            "total": total,
        }

    below_100 = settings.get("package_below_100", {})
    hall_rent = int(below_100.get("hall_rent", 15000))
    decoration = int(below_100.get("decoration", 10000))
    food_rate = int(package.get("food_per_plate", 0))
    food_total = guests * food_rate
    return {
        "rate_type": "below_100",
        "guest_count": guests,
        "unit_rate": food_rate,
        "hall_rent": hall_rent,
        "decoration": decoration,
        "food_total": food_total,
        "total": hall_rent + decoration + food_total,
    }


def conflicting_slot_keys(slot_key, settings=None):
    settings = settings or get_site_settings()
    all_slots = settings.get("slots", [])
    target = next((item for item in all_slots if item.get("key") == slot_key), None)
    conflicts = {slot_key, "full_day"}

    if slot_key == "full_day":
        for item in all_slots:
            if item.get("key"):
                conflicts.add(item["key"])
        return sorted(conflicts)

    if target:
        target_start = parse_time_to_minutes(target.get("start_time"))
        target_end = parse_time_to_minutes(target.get("end_time"))
        if target_start is None or target_end is None:
            target_start, target_end = parse_time_range(target.get("time"))

        if target_start is not None and target_end is not None:
            for item in all_slots:
                other_key = item.get("key")
                if not other_key:
                    continue
                other_start = parse_time_to_minutes(item.get("start_time"))
                other_end = parse_time_to_minutes(item.get("end_time"))
                if other_start is None or other_end is None:
                    other_start, other_end = parse_time_range(item.get("time"))
                if other_start is not None and other_end is not None:
                    if target_start < other_end and other_start < target_end:
                        conflicts.add(other_key)

    return sorted(conflicts)
