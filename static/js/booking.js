/* ============================================================
  booking.js — Booking request flow
  Handles validation, availability checks, request creation, and WhatsApp redirect.
============================================================ */
(function () {
  "use strict";

  // ---- DOM References ----
  const form         = document.getElementById("booking-form");
  const payBtn       = document.getElementById("pay-btn");
  const payBtnText   = document.getElementById("pay-btn-text");
  const payBtnSpinner= document.getElementById("pay-btn-spinner");
  const availStatus  = document.getElementById("availability-status");
  const successPanel = document.getElementById("success-panel");
  const slotCards    = document.querySelectorAll(".slot-card");
  const dateInput    = document.getElementById("date");
  const slotInputs   = document.querySelectorAll('input[name="slot"]');
  const packageSelect = document.getElementById("package");
  const packageDetails = document.getElementById("package-details");
  const guestCountInput = document.getElementById("guest_count");
  const pkgBreakdownEl = document.getElementById("package-estimate-breakdown");
  const pkgTotalEl = document.getElementById("package-estimate-total");

  // ---- Load package config ----
  const pkgConfigEl = document.getElementById("booking-packages-data");
  const pkgConfig = pkgConfigEl ? JSON.parse(pkgConfigEl.textContent || "{}") : {};
  const packagesList = (pkgConfig.packages || []).filter(function (p) { return p.active; });
  const below100 = pkgConfig.below_100 || { hall_rent: 15000, decoration: 10000 };
  const packageAdvanceDays = Number(pkgConfig.advance_days || 8);
  const bookingsStart = pkgConfig.bookings_start || "2026-12-15";
  const isMr = pkgConfig.lang === "mr";

  function toLocalISODate(d) {
    var y = d.getFullYear();
    var m = String(d.getMonth() + 1).padStart(2, "0");
    var day = String(d.getDate()).padStart(2, "0");
    return y + "-" + m + "-" + day;
  }

  function addDaysISO(days) {
    var d = new Date();
    d.setHours(0, 0, 0, 0);
    d.setDate(d.getDate() + days);
    return toLocalISODate(d);
  }

  // ---- Set minimum date (bookings start date or today; 8-day package notice is advisory only) ----
  const today = toLocalISODate(new Date());
  const baseMinDate = today > bookingsStart ? today : bookingsStart;

  function getSelectedPackageKey() {
    return packageSelect ? packageSelect.value.trim() : "";
  }

  function getSelectedPackage() {
    var key = getSelectedPackageKey();
    if (!key) return null;
    return packagesList.find(function (p) { return p.key === key; }) || null;
  }

  function getPackageRecommendedDate() {
    var advDate = addDaysISO(packageAdvanceDays);
    return advDate > baseMinDate ? advDate : baseMinDate;
  }

  const packageNoticeEl = document.getElementById("package-notice");
  const defaultPackageNoticeHTML = packageNoticeEl ? packageNoticeEl.innerHTML : "";
  const defaultPackageNoticeClass = packageNoticeEl ? packageNoticeEl.className : "";

  function updatePackageNotice() {
    if (!packageNoticeEl) return;
    var pkgKey = getSelectedPackageKey();
    var selectedDate = dateInput ? dateInput.value.trim() : "";
    var isShortNotice = pkgKey && selectedDate && selectedDate >= baseMinDate && selectedDate < getPackageRecommendedDate();
    if (isShortNotice) {
      packageNoticeEl.className = "mt-3 flex items-start gap-2 rounded-xl bg-amber-50 border border-amber-300 px-3.5 py-2.5 text-xs text-amber-900";
      var msgEl = packageNoticeEl.querySelector("span");
      if (msgEl) {
        msgEl.innerHTML = isMr
          ? "<strong>अल्प मुदत सूचना:</strong> पॅकेजसाठी सामान्यतः किमान " + packageAdvanceDays + " दिवस आधी कळवणे आवश्यक असते. आपण तरीही ही तारीख बुक करण्याची विनंती पाठवू शकता; पॅकेजची उपलब्धता अ‍ॅडमिनच्या मान्यतेवर अवलंबून असेल."
          : "<strong>Short-notice request:</strong> Packages normally require at least " + packageAdvanceDays + " days' notice, but you can still submit this booking request. Package availability will be confirmed by the admin.";
      }
    } else {
      packageNoticeEl.className = defaultPackageNoticeClass;
      packageNoticeEl.innerHTML = defaultPackageNoticeHTML;
    }
  }

  function formatRupees(n) {
    return "₹" + Number(n).toLocaleString("en-IN");
  }

  function updatePackageUI() {
    var pkg = getSelectedPackage();
    if (dateInput) dateInput.setAttribute("min", baseMinDate);
    updatePackageNotice();

    if (!packageDetails) return;
    if (!pkg) {
      packageDetails.classList.add("hidden");
      clearError("guest_count");
      clearError("package");
      return;
    }

    packageDetails.classList.remove("hidden");
    var guests = guestCountInput ? parseInt(guestCountInput.value, 10) : 100;
    if (isNaN(guests) || guests < 1) {
      if (pkgBreakdownEl) pkgBreakdownEl.textContent = isMr ? "कृपया 1 ते 150 पाहुणे निवडा." : "Enter 1 to 150 guests.";
      if (pkgTotalEl) pkgTotalEl.textContent = "—";
      return;
    }
    if (guests > 150) {
      guests = 150;
      if (guestCountInput) guestCountInput.value = 150;
    }

    var minGuests = Number(pkg.min_guests_for_package || 100);
    var total, text;
    if (guests >= minGuests) {
      var extraGuests = guests - minGuests;
      var baseTotal = minGuests * Number(pkg.price_per_person);
      var extraTotal = extraGuests * Number(pkg.food_per_plate);
      total = baseTotal + extraTotal;
      if (extraGuests > 0) {
        text = isMr
          ? "(" + minGuests + " × " + formatRupees(pkg.price_per_person) + ") + (" + extraGuests + " × " + formatRupees(pkg.food_per_plate) + " अतिरिक्त)"
          : "(" + minGuests + " × " + formatRupees(pkg.price_per_person) + ") + (" + extraGuests + " × " + formatRupees(pkg.food_per_plate) + " extra guests)";
      } else {
        text = isMr
          ? guests + " पाहुणे × " + formatRupees(pkg.price_per_person) + " (हॉल व उपलब्ध डेकोरेशन समाविष्ट)"
          : guests + " guests × " + formatRupees(pkg.price_per_person) + " (hall & available decoration included)";
      }
    } else {
      var food = guests * Number(pkg.food_per_plate);
      total = Number(below100.hall_rent) + Number(below100.decoration) + food;
      text = isMr
        ? formatRupees(below100.hall_rent) + " हॉल + " + formatRupees(below100.decoration) + " डेकोरेशन + (" + guests + " × " + formatRupees(pkg.food_per_plate) + ")"
        : formatRupees(below100.hall_rent) + " hall + " + formatRupees(below100.decoration) + " decoration + (" + guests + " × " + formatRupees(pkg.food_per_plate) + ")";
    }
    if (pkgBreakdownEl) pkgBreakdownEl.textContent = text;
    if (pkgTotalEl) pkgTotalEl.textContent = formatRupees(total);
  }

  if (dateInput) dateInput.setAttribute("min", baseMinDate);
  if (packageSelect) {
    packageSelect.addEventListener("change", function () {
      updatePackageUI();
      clearError("date");
      triggerAvailabilityCheck();
    });
  }
  if (guestCountInput) {
    guestCountInput.addEventListener("input", updatePackageUI);
  }
  updatePackageUI();

  // ---- Highlight selected slot card ----
  slotCards.forEach(function (card) {
    const radio = card.querySelector('input[type="radio"]');
    if (radio && radio.checked) card.classList.add("selected");

    card.addEventListener("click", function () {
      slotCards.forEach(function (c) { c.classList.remove("selected"); });
      card.classList.add("selected");
      if (radio) radio.checked = true;
      triggerAvailabilityCheck();
    });
  });

  // ---- Availability check on date change ----
  if (dateInput) {
    dateInput.addEventListener("change", function () {
      updatePackageNotice();
      triggerAvailabilityCheck();
    });
  }

  // ---- Availability check helper ----
  let availCheckTimeout = null;
  function triggerAvailabilityCheck() {
    clearTimeout(availCheckTimeout);
    availCheckTimeout = setTimeout(checkAvailability, 300);
  }

  function getSelectedSlot() {
    for (var i = 0; i < slotInputs.length; i++) {
      if (slotInputs[i].checked) return slotInputs[i].value;
    }
    return null;
  }

  async function checkAvailability() {
    const date = dateInput ? dateInput.value : null;
    const slot = getSelectedSlot();

    if (!date || !slot) return;

    showAvailabilityStatus("checking", "Checking availability...");
    clearSlotBadges();

    try {
      const res = await fetch("/check-availability", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ date: date, slot: slot, package: getSelectedPackageKey() }),
      });
      const data = await res.json();

      if (!res.ok) {
        showAvailabilityStatus("unavailable", data.error || "Invalid request.");
        return;
      }

      if (data.available) {
        var priceText = data.price ? " (Rs. " + Number(data.price).toLocaleString("en-IN") + ")" : "";
        showAvailabilityStatus(
          "available",
          "This slot is available on " + formatDate(date) + priceText + "."
        );
        setSlotBadge(slot, true);
      } else {
        showAvailabilityStatus(
          "unavailable",
          data.message || "This slot is already booked."
        );
        setSlotBadge(slot, false);
      }
    } catch (err) {
      showAvailabilityStatus("unavailable", "Could not check availability. Please try again.");
    }
  }

  function showAvailabilityStatus(type, msg) {
    if (!availStatus) return;
    availStatus.className = "mb-6 p-4 rounded-xl text-sm font-medium " + type;
    availStatus.textContent = msg;
    availStatus.classList.remove("hidden");
  }

  function clearSlotBadges() {
    document.querySelectorAll(".slot-badge").forEach(function (b) {
      b.className = "slot-badge absolute top-2 right-2 text-xs px-2 py-0.5 rounded-full hidden";
      b.textContent = "";
    });
  }

  function setSlotBadge(slotVal, isAvailable) {
    var card = document.querySelector('.slot-card[data-slot="' + slotVal + '"]');
    if (!card) return;
    var badge = card.querySelector(".slot-badge");
    if (!badge) return;
    badge.classList.remove("hidden");
    if (isAvailable) {
      badge.className = "slot-badge available-badge absolute top-2 right-2 text-xs px-2 py-0.5 rounded-full";
      badge.textContent = "Free";
    } else {
      badge.className = "slot-badge unavailable-badge absolute top-2 right-2 text-xs px-2 py-0.5 rounded-full";
      badge.textContent = "Booked";
    }
  }

  function formatDate(dateStr) {
    var d = new Date(dateStr + "T00:00:00");
    return d.toLocaleDateString("en-IN", { day: "numeric", month: "long", year: "numeric" });
  }

  // ---- Form Validation ----
  function showError(id, msg) {
    var el = document.getElementById(id + "-error");
    if (el) { el.textContent = msg; el.classList.remove("hidden"); }
  }
  function clearError(id) {
    var el = document.getElementById(id + "-error");
    if (el) { el.textContent = ""; el.classList.add("hidden"); }
  }
  function clearAllErrors() {
    ["name", "phone", "event_type", "date", "slot", "package", "guest_count", "consent"].forEach(clearError);
  }

  function validateForm() {
    clearAllErrors();
    var valid = true;

    var name = document.getElementById("name").value.trim();
    var phone = document.getElementById("phone").value.trim();
    var eventType = document.getElementById("event_type").value.trim();
    var date = dateInput ? dateInput.value.trim() : "";
    var slot = getSelectedSlot();
    var pkgKey = getSelectedPackageKey();
    var consent = document.getElementById("consent").checked;

    if (!name) { showError("name", "Please enter your full name."); valid = false; }
    if (!phone || phone.length !== 10 || !/^\d{10}$/.test(phone)) {
      showError("phone", "Please enter a valid 10-digit mobile number."); valid = false;
    }
    if (!eventType) { showError("event_type", "Please select your event type."); valid = false; }
    if (!date) {
      showError("date", "Please select an event date."); valid = false;
    } else if (date < baseMinDate) {
      showError("date", "Bookings start from " + formatDate(baseMinDate) + "."); valid = false;
    }
    if (!slot) { showError("slot", "Please select a time slot."); valid = false; }
    if (pkgKey) {
      var guests = guestCountInput ? parseInt(guestCountInput.value, 10) : 0;
      if (isNaN(guests) || guests < 1 || guests > 150) {
        showError("guest_count", "Please enter guest count between 1 and 150.");
        valid = false;
      }
    }
    if (!consent) { showError("consent", "Please accept the privacy policy."); valid = false; }

    return valid;
  }

  // ---- Set button loading state ----
  function setLoading(isLoading, msg) {
    payBtn.disabled = isLoading;
    payBtnText.textContent = msg || (isLoading ? "Processing..." : "Send Booking Request");
    if (payBtnSpinner) {
      if (isLoading) payBtnSpinner.classList.remove("hidden");
      else payBtnSpinner.classList.add("hidden");
    }
  }

  // ---- Form Submit → Request flow ----
  if (form) {
    form.addEventListener("submit", async function (e) {
      e.preventDefault();
      if (!validateForm()) return;

      setLoading(true, "Sending request...");

      var name      = document.getElementById("name").value.trim();
      var phone     = document.getElementById("phone").value.trim();
      var eventType = document.getElementById("event_type").value.trim();
      var date      = dateInput.value.trim();
      var slot      = getSelectedSlot();
      var pkgKey    = getSelectedPackageKey();
      var guestCount = pkgKey && guestCountInput ? parseInt(guestCountInput.value, 10) : null;

      // 1. Create booking request
      var orderData;
      try {
        var orderRes = await fetch("/create-booking-request", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: name,
            phone: phone,
            event_type: eventType,
            date: date,
            slot: slot,
            package: pkgKey,
            guest_count: guestCount,
            consent: document.getElementById("consent").checked,
          }),
        });
        orderData = await orderRes.json();
        if (!orderRes.ok) {
          showAvailabilityStatus("unavailable", orderData.error || "Failed to create request.");
          setLoading(false);
          return;
        }
      } catch (err) {
        showAvailabilityStatus("unavailable", "Network error. Please try again.");
        setLoading(false);
        return;
      }

      setLoading(false, "Send Booking Request");

      // 2. Show success & redirect to WhatsApp
      form.classList.add("hidden");
      successPanel.classList.remove("hidden");
      var pidEl = document.getElementById("success-payment-id");
      if (pidEl) pidEl.textContent = "Your request is under review.";

      setTimeout(function () {
        window.location.href = orderData.whatsapp_url;
      }, 2500);

    });
  }
})();
