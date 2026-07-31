
import csv
import io
import os
import random
import re
import secrets
import requests
from datetime import date, datetime, timezone
from functools import wraps

from flask import (Flask, render_template, request, redirect, url_for,
                    session, flash, Response, jsonify)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from jinja2 import DictLoader

ADMIN_SECRET = os.environ.get("TRIPNEST_ADMIN_SECRET", "TRIPNEST@ADMIN")


SSLCZ_STORE_ID = os.environ.get("SSLCOMMERZ_STORE_ID", "testbox")
SSLCZ_STORE_PASSWORD = os.environ.get("SSLCOMMERZ_STORE_PASSWORD", "qwerty")
SSLCZ_IS_SANDBOX = os.environ.get("SSLCOMMERZ_SANDBOX", "1") not in ("0", "false", "False", "")
SSLCZ_API_URL = (
    "https://sandbox.sslcommerz.com/gwprocess/v4/api.php"
    if SSLCZ_IS_SANDBOX else
    "https://securepay.sslcommerz.com/gwprocess/v4/api.php"
)
SSLCZ_VALIDATION_URL = (
    "https://sandbox.sslcommerz.com/validator/api/validationserverAPI.php"
    if SSLCZ_IS_SANDBOX else
    "https://securepay.sslcommerz.com/validator/api/validationserverAPI.php"
)
# Public base URL the app is reachable at (SSLCommerz redirects the customer's
# browser back here). For local testing with the sandbox this can stay as-is;
# for a real deployment set APP_BASE_URL to your live https:// domain.
APP_BASE_URL = os.environ.get("APP_BASE_URL", "http://127.0.0.1:5000")

# BANNER IMAGES: এই list theke প্রতিবার page load-e ekta random ছবি বেছে নেওয়া হবে,
# তাই banner-e "ek ekbar ek e ta pic" (rotate hoye) দেখাবে। চাইলে এখানে আরো link add/remove kora jabe।
BANNER_IMAGES = [
    "https://images.unsplash.com/photo-1590123047455-e6a7c209cd57?w=1200&q=80",  # Bangladesh beach cliff
    "https://images.unsplash.com/photo-1506929562872-bb421503ef21?w=1200&q=80",  # tropical beach
    "https://images.unsplash.com/photo-1519046904884-53103b34b206?w=1200&q=80",  # sea coastline
    "https://images.unsplash.com/photo-1507525428034-b723cf961d3e?w=1200&q=80",  # beach sunset
    "https://images.unsplash.com/photo-1544551763-46a013bb70d5?w=1200&q=80",  # boat on sea
]

# DEFAULT PICTURES: admin ekhane kichu na dile (image URL field khali thakle), ei default
# pic gula customer-der jonno dekhano hobe — jate hotel room o food menu section kokhono
# fully blank na thake. Admin chaile form-e own link diye ei default overwrite korte pare.
# NOTE: picsum.photos-er seed-based URL use kora hocche, karon nirdishto Unsplash photo ID
# majhe majhe delete/invalid hoye jay (jar fole "Standard" room-er moto broken image dekha
# diyechilo) — picsum-er seed link permanent-i thake, same seed mane always same chobi.
DEFAULT_ROOM_IMAGE = "https://picsum.photos/seed/tripnest-room-default/1200/800"
DEFAULT_FOOD_IMAGE = "https://picsum.photos/seed/tripnest-food-default/1200/800"

# ROOM TYPE PICTURES: admin jodi kono hotel room-e nijer chobi na deu (image_url field
# khali thake), tahole ei dictionary theke oi room_type onujayi ekta distinct default
# chobi bosano hoy — fole "Standard", "Deluxe", "Suite" etc. sob alada alada dekhabe,
# sobar jonno ekই generic chobi ar dekhabe na.
ROOM_TYPE_IMAGES = {
    "Standard": "https://picsum.photos/seed/tripnest-room-standard/1200/800",
    "Deluxe": "https://picsum.photos/seed/tripnest-room-deluxe/1200/800",
    "Suite": "https://picsum.photos/seed/tripnest-room-suite/1200/800",
    "Family": "https://picsum.photos/seed/tripnest-room-family/1200/800",
    "Executive": "https://picsum.photos/seed/tripnest-room-executive/1200/800",
}


def room_image(h):
    """Hotel room-er jonne dekhanor chobi thik kore: admin nijer image_url dile seta
    priority pabe, na dile room_type onujayi ROOM_TYPE_IMAGES theke ekta distinct
    default chobi ashbe, r kono kichu na miললেও general DEFAULT_ROOM_IMAGE fallback."""
    if h is not None and getattr(h, "image_url", None):
        return h.image_url
    room_type = getattr(h, "room_type", None) if h is not None else None
    return ROOM_TYPE_IMAGES.get(room_type, DEFAULT_ROOM_IMAGE)


def _locations_match(location, destination):
    """Hotel-er location ar tour-er destination "same place" kina check kore, case
    ar extra space ignore kore, ebong ekta arekta-r modhye substring hisebeo match
    kore (jate 'Cox's Bazar' hotel location, 'cox's bazar' tour destination-er
    sathe thik-i mile jay)."""
    loc = (location or "").strip().lower()
    dest = (destination or "").strip().lower()
    if not loc or not dest:
        return False
    return loc == dest or loc in dest or dest in loc


def hotels_for_destination(hotel_rooms, destination):
    """Shudhu oi tour-er destination-er sathe milse emon hotel_rooms filter kore
    return kore — ekhane theke shob destination-er hotel ekshathe show hoya
    bondho hobe, customer shudhu prsangik hotel-i dekhbe."""
    return [h for h in hotel_rooms if _locations_match(h.location, destination)]


def buses_for_destination(buses, destination):
    """Shudhu oi tour-er destination-er route wala bus gulo filter kore return kore
    (jemon route='Dhaka -> Cox's Bazar' hoy, destination='cox's bazar' hole match
    hobe) — jate ekta destination-er tour-e onno destination-er bus na dekhay."""
    return [bu for bu in buses if _locations_match(bu.route, destination)]


db = SQLAlchemy()


# ==================================================================== MODELS
class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)  # customer / staff / admin
    email = db.Column(db.String(120))
    mobile = db.Column(db.String(20))

    def set_password(self, raw):
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw):
        return check_password_hash(self.password_hash, raw)


class Tour(db.Model):
    __tablename__ = "tours"
    id = db.Column(db.Integer, primary_key=True)
    place_name = db.Column(db.String(150), nullable=False)
    destination = db.Column(db.String(150), nullable=False)
    duration = db.Column(db.String(80))
    price = db.Column(db.Float, default=0)
    food_cost = db.Column(db.Float, default=0)
    food_image_url = db.Column(db.String(500))
    food_breakfast = db.Column(db.Text)
    food_lunch = db.Column(db.Text)
    food_dinner = db.Column(db.Text)
    hotel_cost = db.Column(db.Float, default=0)
    total_cost = db.Column(db.Float, default=0)
    total_seats = db.Column(db.Integer, default=0)
    available_seats = db.Column(db.Integer, default=0)
    tour_start_date = db.Column(db.String(20))
    tour_end_date = db.Column(db.String(20))
    description = db.Column(db.Text)
    bus_id = db.Column(db.Integer, db.ForeignKey("buses.id"))
    hotel_room_id = db.Column(db.Integer, db.ForeignKey("hotel_rooms.id"))


class Staff(db.Model):
    __tablename__ = "staff"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(30))
    tour_place = db.Column(db.String(150))
    experience = db.Column(db.Integer, default=0)
    status = db.Column(db.String(30), default="Available")  # Available / On Tour / On Leave
    approval_status = db.Column(db.String(20), default="Approved")  # Pending / Approved


class HotelRoom(db.Model):
    __tablename__ = "hotel_rooms"
    id = db.Column(db.Integer, primary_key=True)
    hotel_name = db.Column(db.String(150), nullable=False)
    location = db.Column(db.String(150), nullable=False)
    room_type = db.Column(db.String(80), nullable=False)   # Standard / Deluxe / Suite ...
    price_per_night = db.Column(db.Float, default=0)
    total_rooms = db.Column(db.Integer, default=0)
    available_rooms = db.Column(db.Integer, default=0)
    description = db.Column(db.Text)
    image_url = db.Column(db.String(500))


class Bus(db.Model):
    __tablename__ = "buses"
    id = db.Column(db.Integer, primary_key=True)
    operator_name = db.Column(db.String(150), nullable=False)
    route = db.Column(db.String(150))                       # e.g. Dhaka -> Cox's Bazar
    bus_type = db.Column(db.String(20), default="AC")        # AC / Non-AC
    price_per_seat = db.Column(db.Float, default=0)
    total_seats = db.Column(db.Integer, default=0)
    available_seats = db.Column(db.Integer, default=0)


class BusSeat(db.Model):
    __tablename__ = "bus_seats"
    id = db.Column(db.Integer, primary_key=True)
    bus_id = db.Column(db.Integer, db.ForeignKey("buses.id"), nullable=False)
    seat_number = db.Column(db.Integer, nullable=False)
    is_booked = db.Column(db.Boolean, default=False)
    booking_id = db.Column(db.Integer, db.ForeignKey("bookings.id"))


class Booking(db.Model):
    __tablename__ = "bookings"
    id = db.Column(db.Integer, primary_key=True)
    customer_name = db.Column(db.String(80), nullable=False)
    phone = db.Column(db.String(30))
    tour_id = db.Column(db.Integer, db.ForeignKey("tours.id"))
    tour_place = db.Column(db.String(150))
    total_price = db.Column(db.Float, default=0)
    num_people = db.Column(db.Integer, default=1)
    booking_date = db.Column(db.String(20))
    status = db.Column(db.String(20), default="Pending")  # Pending / Confirmed / Cancelled
    assigned_staff = db.Column(db.String(120), default="Unassigned")
    payment_status = db.Column(db.String(20), default="Unpaid")  # Unpaid / Paid
    tran_id = db.Column(db.String(64))       # SSLCommerz transaction id
    payment_method = db.Column(db.String(40))  # e.g. bKash, Nagad, VISA, offline...
    hotel_room_id = db.Column(db.Integer, db.ForeignKey("hotel_rooms.id"))
    hotel_name = db.Column(db.String(150))
    room_type = db.Column(db.String(80))
    bus_id = db.Column(db.Integer, db.ForeignKey("buses.id"))
    bus_operator = db.Column(db.String(150))
    bus_type = db.Column(db.String(20))
    seat_numbers = db.Column(db.String(200))   # comma-separated bus seat numbers, e.g. "3,4,7"


class CustomRequest(db.Model):
    __tablename__ = "custom_requests"
    id = db.Column(db.Integer, primary_key=True)
    customer_name = db.Column(db.String(80), nullable=False)
    phone = db.Column(db.String(30))
    destination = db.Column(db.String(150))
    num_people = db.Column(db.Integer, default=1)
    notes = db.Column(db.Text)
    status = db.Column(db.String(20), default="Pending")  # Pending / Proposed / Accepted
    proposed_price = db.Column(db.Float)
    proposed_start_date = db.Column(db.String(20))
    proposed_end_date = db.Column(db.String(20))


class Review(db.Model):
    __tablename__ = "reviews"
    id = db.Column(db.Integer, primary_key=True)
    tour_id = db.Column(db.Integer)
    tour_place = db.Column(db.String(150))
    customer_name = db.Column(db.String(80))
    rating = db.Column(db.Integer, default=5)
    comment = db.Column(db.Text)
    created_at = db.Column(db.String(20), default=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d"))

# ================================================================ FLASK APP
app = Flask(__name__)

# PERMANENT DB FIX: script jekhaneই thakuk (kopi/move hole o), database file always
# ekই fixed, permanent folder-e thakbe (user-er home directory), tai purono data kokhono
# hariye jabe na. Folder na thakle auto create kore neya hocche.
basedir = os.path.join(os.path.expanduser("~"), ".tripnest_data")
os.makedirs(basedir, exist_ok=True)
app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{os.path.join(basedir, 'tripnest.db')}"
def _load_secret_key():
    env_key = os.environ.get("TRIPNEST_SECRET_KEY")
    if env_key:
        return env_key
    key_path = os.path.join(basedir, "secret_key")
    if os.path.exists(key_path):
        with open(key_path) as fh:
            return fh.read().strip()
    new_key = secrets.token_hex(32)
    with open(key_path, "w") as fh:
        fh.write(new_key)
    return new_key

app.config["SECRET_KEY"] = _load_secret_key()
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
db.init_app(app)

# FIX: Registing the custom filter properly directly on the Jinja environment environment before templates load
def money_filter(val):
    if val is None:
        return "৳0.00"
    return f"৳{val:,.2f}"

app.jinja_env.filters['money'] = money_filter

# প্রতিবার page render হওয়ার সময় BANNER_IMAGES থেকে random একটা ছবি বেছে
# সব template-e "banner_image" variable হিসেবে পাঠানো হচ্ছে।
@app.context_processor
def inject_globals():
    """Rotating banner image + live inventory stats for every template."""
    open_seats = departures = total_seats = 0
    try:
        tours = Tour.query.all()
        departures = len(tours)
        open_seats = sum((t.available_seats or 0) for t in tours)
        total_seats = sum((t.total_seats or 0) for t in tours)
    except Exception:
        pass
    reserved = total_seats - open_seats
    reserved_pct = int(round((reserved / total_seats) * 100)) if total_seats else 0
    return {
        "banner_image": random.choice(BANNER_IMAGES),
        "open_seats": open_seats,
        "departures": departures,
        "reserved_pct": reserved_pct,
    }

# ---------------------------------------------------- embedded templates --
TEMPLATES = {
'landing.html': '{% extends "base.html" %}\n{% block title %}TripNest Pro{% endblock %}\n{% block body %}\n<div class="hero-3d-wrap">\n  <div class="hero-orb hero-orb-1"></div>\n  <div class="hero-orb hero-orb-2"></div>\n  <div class="hero-float hero-float-1">🏝️</div>\n  <div class="hero-float hero-float-2">✈️</div>\n  <div class="hero-float hero-float-3">🗺️</div>\n  <div class="hero-float hero-float-4">🧳</div>\n\n  <div class="landing-card subtle-card">\n    <div class="logo-mark">Date · Destination · Experience</div>\n      <h1>🌍 TripNest Pro</h1>\n      <div class="tagline">Premium Tour Management — Bangladesh &amp; Beyond</div>\n\n      <div class="hero-stats">\n        <div class="hero-stat"><div class="hero-stat-num">{{ total_tours }}+</div><div class="hero-stat-lbl">Tour Packages</div></div>\n        <div class="hero-stat"><div class="hero-stat-num">{{ total_customers }}+</div><div class="hero-stat-lbl">Happy Travelers</div></div>\n        <div class="hero-stat"><div class="hero-stat-num">{{ total_bookings }}+</div><div class="hero-stat-lbl">Bookings Made</div></div>\n      </div>\n\n      <div class="divider"></div>\n      <div class="stack">\n        <a class="btn btn-coral" href="{{ url_for(\'login\') }}">🔐 Login to Dashboard</a>\n        <a class="btn btn-outline-coral" href="{{ url_for(\'register\') }}">📝 Create New Account</a>\n      </div>\n      {% if not has_admin %}\n        <div class="notice">⚠ No Admin found yet. Register an Admin account.<br>Secret Key: <span class="mono">{{ admin_secret }}</span></div>\n      {% else %}\n        <div class="notice muted">Please login to continue.</div>\n      {% endif %}\n  </div>\n</div>\n\n<div class="splash-screen" id="splashScreen">\n  <div class="splash-icon">🌍</div>\n  <div class="splash-title">TripNest Pro</div>\n  <div class="splash-sub">Premium Tour Management, Digitally</div>\n  <div class="splash-progress-track"><div class="splash-progress-bar"></div></div>\n  <div class="splash-loading-text">Loading your travel experience...</div>\n</div>\n\n<script>\n(function(){\n  var splash = document.getElementById(\'splashScreen\');\n  if (!splash) return;\n  setTimeout(function(){\n    splash.classList.add(\'hide\');\n    setTimeout(function(){ splash.remove(); }, 650);\n  }, 1500);\n})();\n</script>\n{% endblock %}\n',
'_staff_form.html': '{% set edit = s if s is defined else None %}\n<div class="panel">\n  <div class="panel-title">👤 {{ \'Edit Staff\' if edit else \'Add Staff\' }}</div>\n  <form method="POST" action="{{ url_for(\'save_staff\') }}">\n    <input type="hidden" name="id" value="{{ edit.id if edit else \'\' }}">\n    <div class="field"><label>Full Name</label><input type="text" name="name" value="{{ edit.name if edit else \'\' }}"></div>\n    <div class="field"><label>Phone</label><input type="tel" name="phone" value="{{ edit.phone if edit else \'\' }}"></div>\n    <div class="field"><label>Tour Place</label><input type="text" name="tour_place" value="{{ edit.tour_place if edit else \'\' }}"></div>\n    <div class="field"><label>Experience (years)</label><input type="number" name="experience" value="{{ edit.experience if edit else \'\' }}"></div>\n    <div class="field"><label>Status</label>\n      <select name="status">\n        {% for o in [\'Available\',\'On Tour\',\'On Leave\'] %}\n        <option {{ \'selected\' if edit and edit.status==o }}>{{ o }}</option>\n        {% endfor %}\n      </select>\n    </div>\n    <button class="btn btn-success" type="submit">💾 Save Staff</button>\n  </form>\n</div>\n',
'admin_dashboard.html': '{% extends "base.html" %}\n{% block title %}Admin — TripNest Pro{% endblock %}\n{% block body %}\n<div class="dashboard-container">\n<div class="sidebar">\n  <div class="sidebar-brand">\n    <div class="avatar-tn">TN</div>\n    <div>\n      <div class="brand-name">TripNest Pro</div>\n      <div class="brand-sub">Tour operations</div>\n    </div>\n  </div>\n  <div class="tabs-vertical">\n    <a class="tab-link {{ \'active\' if tab==\'bookings\' }}" href="{{ url_for(\'admin_dashboard\', tab=\'bookings\') }}">📋 Bookings</a>\n    <a class="tab-link {{ \'active\' if tab==\'tours\' }}" href="{{ url_for(\'admin_dashboard\', tab=\'tours\') }}">🏝 Tours Inventory</a>\n    <a class="tab-link {{ \'active\' if tab==\'hotels\' }}" href="{{ url_for(\'admin_dashboard\', tab=\'hotels\') }}">🏨 Hotels &amp; Rooms</a>\n    <a class="tab-link {{ \'active\' if tab==\'buses\' }}" href="{{ url_for(\'admin_dashboard\', tab=\'buses\') }}">🚌 Bus Fleet</a>\n    <a class="tab-link {{ \'active\' if tab==\'staff\' }}" href="{{ url_for(\'admin_dashboard\', tab=\'staff\') }}">👥 Staff Members</a>\n    <a class="tab-link {{ \'active\' if tab==\'custom\' }}" href="{{ url_for(\'admin_dashboard\', tab=\'custom\') }}">📩 Custom Requests</a>\n    <a class="tab-link {{ \'active\' if tab==\'reports\' }}" href="{{ url_for(\'admin_dashboard\', tab=\'reports\') }}">📊 Reports Overview</a>\n    <a class="tab-link {{ \'active\' if tab==\'users\' }}" href="{{ url_for(\'admin_dashboard\', tab=\'users\') }}">🔑 System Users</a>\n    <a class="tab-link {{ \'active\' if tab==\'profile\' }}" href="{{ url_for(\'admin_dashboard\', tab=\'profile\') }}">⚙️ Admin Profile</a>\n  </div>\n  <div class="sidebar-footer">\n    <div class="connected-db">● Connected to tripnest.db</div>\n  </div>\n</div>\n<div class="main-content">\n<div class="topbar">\n  <div>\n    <div class="tour-ops-tag">TOUR OPERATIONS</div>\n    <div class="main-title">Today at TripNest Pro</div>\n    <div class="main-subtitle">A clear view of inventory, bookings, and system status.</div>\n  </div>\n  <div class="row" style="gap:12px">\n    <span class="live-data-tag"><span class="live-dot"></span>Live data · Auto Refresh</span>\n    <a class="btn btn-outline btn-sm" href="{{ url_for(\'logout\') }}">🚪 Logout ({{ cur_user.username }})</a>\n  </div>\n</div>\n<div class="content">\n\n  \n  <div class="banner-3d" style="background-image:url(\'{{ banner_image }}\')">\n    <div class="banner-3d-overlay"></div>\n    <div class="banner-3d-inner">\n      <div class="banner-tag">INVENTORY PULSE</div>\n      <h2> open_seats  open seats across  departures  departures.</h2>\n      <p> reserved_pct % of the current inventory is already reserved.</p>\n    </div>\n  </div>\n\n{% if tab == \'bookings\' %}\n  <div class="panel">\n    <div class="panel-title">📋 Manage Bookings</div>\n    <div class="row" style="margin-bottom:12px; justify-content: space-between;">\n      <div class="row" style="gap:6px">\n        {% for s in [\'All\',\'Pending\',\'Confirmed\',\'Cancelled\'] %}\n          <a class="btn {{ \'btn-teal\' if status_filter==s else \'btn-ghost\' }} btn-sm" href="{{ url_for(\'admin_dashboard\', tab=\'bookings\', status=s, q=keyword) }}">{{ s }}</a>\n        {% endfor %}\n      </div>\n      <form method="GET" class="row" style="gap:8px">\n        <input type="hidden" name="tab" value="bookings">\n        <input type="hidden" name="status" value="{{ status_filter }}">\n        <input class="search-input" style="max-width:220px" type="text" name="q" placeholder="🔍 Search..." value="{{ keyword }}">\n        <button class="btn btn-teal btn-sm" type="submit">Search</button>\n      </form>\n      <a class="btn btn-outline btn-sm" href="{{ url_for(\'export_bookings\') }}">📤 Export CSV</a>\n    </div>\n    {% if bookings|length == 0 %}\n      <div class="empty-state">No bookings found.</div>\n    {% else %}\n    <div style="overflow-x:auto"><table class="data">\n      <tr><th>ID</th><th>Customer</th><th>Phone</th><th>Tour</th><th>Hotel/Room</th><th>Bus</th><th>Cost</th><th>Date</th><th>Status</th><th>Payment</th><th>Staff</th><th></th></tr>\n      {% for b in bookings %}\n      <tr>\n        <td class="mono">#{{ b.id }}</td><td>{{ b.customer_name }}</td><td>{{ b.phone }}</td><td>{{ b.tour_place }}</td>\n        <td>{{ b.hotel_name or \'—\' }}</td>\n        <td>{{ (b.bus_operator + \' (\' + b.bus_type + \')\') if b.bus_operator else \'—\' }}</td>\n        <td class="mono">{{ b.total_price|money }}</td><td>{{ b.booking_date }}</td>\n        <td><span class="tag {{ b.status|lower }}">{{ b.status }}</span></td>\n        <td><span class="tag {{ b.payment_status|lower }}">{{ b.payment_status }}</span></td>\n        <td>{{ b.assigned_staff }}</td>\n        <td class="row" style="gap:6px">\n          <button class="btn btn-success btn-sm" type="button" onclick="document.getElementById(\'assign-{{ b.id }}\').style.display=\'table-row\'" {{ \'disabled\' if b.status==\'Cancelled\' }}>Assign</button>\n          {% if b.payment_status != \'Paid\' and b.status != \'Cancelled\' %}\n          <form method="POST" action="{{ url_for(\'admin_mark_paid\', booking_id=b.id) }}" onsubmit="return confirm(\'Mark booking #{{ b.id }} as paid?\')">\n            <button class="btn btn-teal btn-sm" type="submit">💰 Mark Paid</button>\n          </form>\n          {% endif %}\n          <form method="POST" action="{{ url_for(\'admin_cancel_booking\', booking_id=b.id) }}" onsubmit="return confirm(\'Cancel booking #{{ b.id }}?\')">\n            <button class="btn btn-danger btn-sm" type="submit" {{ \'disabled\' if b.status==\'Cancelled\' }}>Cancel</button>\n          </form>\n          {% if b.status == \'Cancelled\' %}\n          <form method="POST" action="{{ url_for(\'delete_booking\', booking_id=b.id) }}" onsubmit="return confirm(\'Permanently delete booking #{{ b.id }}? This cannot be undone.\')">\n            <button class="btn btn-outline btn-sm" type="submit">🗑</button>\n          </form>\n          {% endif %}\n        </td>\n      </tr>\n      <tr id="assign-{{ b.id }}" style="display:none">\n        <td colspan="12">\n          <form method="POST" action="{{ url_for(\'assign_staff\', booking_id=b.id) }}" class="row" style="gap:8px; background: #f8fafc; padding: 12px; border-radius: 8px;">\n            <select name="staff_name" class="grow">\n              {% if approved_staff|length == 0 %}<option disabled>No approved staff available</option>\n              {% else %}{% for s in approved_staff %}<option>{{ s.name }}</option>{% endfor %}\n              {% endif %}\n            </select>\n            <button class="btn btn-success btn-sm" type="submit" {{ \'disabled\' if approved_staff|length==0 }}>✅ Confirm Assignment</button>\n          </form>\n        </td>\n      </tr>\n      {% endfor %}\n    </table></div>\n    {% endif %}\n  </div>\n\n{% elif tab == \'tours\' %}\n  <div class="panel">\n    <div class="row" style="justify-content:space-between;margin-bottom:12px">\n      <div class="panel-title" style="margin:0">🏝 Manage Tours</div>\n      <button class="btn btn-teal btn-sm" type="button" onclick="document.getElementById(\'tour-form-new\').style.display=\'block\'">➕ Add Tour</button>\n    </div>\n\n    <div id="tour-form-new" style="display:none;margin-bottom:16px">\n      {% include "_tour_form.html" with context %}\n    </div>\n\n    {% if tours|length == 0 %}\n      <div class="empty-state">No tours found.</div>\n    {% else %}\n    <div style="overflow-x:auto"><table class="data">\n      <tr><th>Place</th><th>Dest.</th><th>Start</th><th>End</th><th>Duration</th><th>Seats</th><th>Cost</th><th></th></tr>\n      {% for t in tours %}\n      <tr>\n        <td><b>{{ t.place_name }}</b></td><td>{{ t.destination }}</td><td>{{ t.tour_start_date }}</td><td>{{ t.tour_end_date }}</td>\n        <td>{{ t.duration }}</td><td>{{ t.available_seats }}/{{ t.total_seats }}</td><td class="mono">{{ t.total_cost|money }}</td>\n        <td class="row" style="gap:6px">\n          <button class="btn btn-warning btn-sm" type="button" onclick="document.getElementById(\'tour-form-{{ t.id }}\').style.display=\'block\'">✏</button>\n          <form method="POST" action="{{ url_for(\'delete_tour\', tour_id=t.id) }}" onsubmit="return confirm(\'Delete {{ t.place_name }}?\')">\n            <button class="btn btn-danger btn-sm" type="submit">🗑</button>\n          </form>\n        </td>\n      </tr>\n      <tr id="tour-form-{{ t.id }}" style="display:none"><td colspan="8">\n        {% include "_tour_form.html" with context %}\n      </td></tr>\n      {% endfor %}\n    </table></div>\n    {% endif %}\n  </div>\n\n{% elif tab == \'hotels\' %}\n  <div class="panel">\n    <div class="row" style="justify-content:space-between;margin-bottom:12px">\n      <div class="panel-title" style="margin:0">🏨 Manage Hotels &amp; Rooms</div>\n      <button class="btn btn-teal btn-sm" type="button" onclick="document.getElementById(\'hotel-form-new\').style.display=\'block\'">➕ Add Hotel Room</button>\n    </div>\n    <div id="hotel-form-new" style="display:none;margin-bottom:16px">\n      {% include "_hotel_form.html" with context %}\n    </div>\n    {% if hotel_rooms|length == 0 %}\n      <div class="empty-state">No hotel rooms found. Add one so customers can pick a hotel when booking.</div>\n    {% else %}\n    <div style="overflow-x:auto"><table class="data">\n      <tr><th>Pic</th><th>Hotel</th><th>Location</th><th>Room Type</th><th>Price/Night</th><th>Rooms</th><th></th></tr>\n      {% for h in hotel_rooms %}\n      <tr>\n        <td><img src="{{ room_image(h) }}" alt="{{ h.room_type }}" style="width:56px;height:44px;object-fit:cover;border-radius:6px;border:1px solid var(--border-dark)"></td>\n        <td><b>{{ h.hotel_name }}</b></td><td>{{ h.location }}</td><td>{{ h.room_type }}</td>\n        <td class="mono">{{ h.price_per_night|money }}</td><td>{{ h.available_rooms }}/{{ h.total_rooms }}</td>\n        <td class="row" style="gap:6px">\n          <button class="btn btn-warning btn-sm" type="button" onclick="document.getElementById(\'hotel-form-{{ h.id }}\').style.display=\'block\'">✏</button>\n          <form method="POST" action="{{ url_for(\'delete_hotel_room\', hotel_room_id=h.id) }}" onsubmit="return confirm(\'Delete {{ h.hotel_name }} - {{ h.room_type }}?\')">\n            <button class="btn btn-danger btn-sm" type="submit">🗑</button>\n          </form>\n        </td>\n      </tr>\n      <tr id="hotel-form-{{ h.id }}" style="display:none"><td colspan="7">\n        {% include "_hotel_form.html" with context %}\n      </td></tr>\n      {% endfor %}\n    </table></div>\n    {% endif %}\n  </div>\n\n{% elif tab == \'buses\' %}\n  <div class="panel">\n    <div class="row" style="justify-content:space-between;margin-bottom:12px">\n      <div class="panel-title" style="margin:0">🚌 Manage Bus Fleet</div>\n      <button class="btn btn-teal btn-sm" type="button" onclick="document.getElementById(\'bus-form-new\').style.display=\'block\'">➕ Add Bus</button>\n    </div>\n    <div id="bus-form-new" style="display:none;margin-bottom:16px">\n      {% include "_bus_form.html" with context %}\n    </div>\n    {% if buses|length == 0 %}\n      <div class="empty-state">No buses found. Add AC/Non-AC buses so customers can pick one when booking.</div>\n    {% else %}\n    <div style="overflow-x:auto"><table class="data">\n      <tr><th>Operator</th><th>Route</th><th>Type</th><th>Price/Seat</th><th>Seats</th><th></th></tr>\n      {% for bu in buses %}\n      <tr>\n        <td><b>{{ bu.operator_name }}</b></td><td>{{ bu.route or \'—\' }}</td>\n        <td><span class="tag {{ \'ok\' if bu.bus_type==\'AC\' else \'pending\' }}">{{ bu.bus_type }}</span></td>\n        <td class="mono">{{ bu.price_per_seat|money }}</td><td>{{ bu.available_seats }}/{{ bu.total_seats }}</td>\n        <td class="row" style="gap:6px">\n          <button class="btn btn-warning btn-sm" type="button" onclick="document.getElementById(\'bus-form-{{ bu.id }}\').style.display=\'block\'">✏</button>\n          <form method="POST" action="{{ url_for(\'delete_bus\', bus_id=bu.id) }}" onsubmit="return confirm(\'Delete {{ bu.operator_name }}?\')">\n            <button class="btn btn-danger btn-sm" type="submit">🗑</button>\n          </form>\n        </td>\n      </tr>\n      <tr id="bus-form-{{ bu.id }}" style="display:none"><td colspan="6">\n        {% include "_bus_form.html" with context %}\n      </td></tr>\n      {% endfor %}\n    </table></div>\n    {% endif %}\n  </div>\n\n{% elif tab == \'staff\' %}\n  <div class="panel">\n    <div class="row" style="justify-content:space-between;margin-bottom:12px">\n      <div class="panel-title" style="margin:0">👥 Manage Staff</div>\n      <button class="btn btn-teal btn-sm" type="button" onclick="document.getElementById(\'staff-form-new\').style.display=\'block\'">➕ Add Staff</button>\n    </div>\n    <div id="staff-form-new" style="display:none;margin-bottom:16px">\n      {% include "_staff_form.html" with context %}\n    </div>\n    {% if staff_list|length == 0 %}\n      <div class="empty-state">No staff found.</div>\n    {% else %}\n    <div style="overflow-x:auto"><table class="data">\n      <tr><th>Name</th><th>Phone</th><th>Tour Place</th><th>Exp (yrs)</th><th>Status</th><th>Approval</th><th></th></tr>\n      {% for s in staff_list %}\n      <tr>\n        <td>{{ s.name }}</td><td>{{ s.phone }}</td><td>{{ s.tour_place }}</td><td>{{ s.experience }}</td>\n        <td><span class="tag available">{{ s.status }}</span></td>\n        <td><span class="tag {{ \'ok\' if s.approval_status==\'Approved\' else \'pending\' }}">{{ s.approval_status }}</span></td>\n        <td class="row" style="gap:6px">\n          {% if s.approval_status != \'Approved\' %}\n          <form method="POST" action="{{ url_for(\'approve_staff\', staff_id=s.id) }}">\n            <button class="btn btn-success btn-sm" type="submit">Approve</button>\n          </form>\n          {% endif %}\n          <button class="btn btn-warning btn-sm" type="button" onclick="document.getElementById(\'staff-form-{{ s.id }}\').style.display=\'block\'">✏</button>\n          <form method="POST" action="{{ url_for(\'delete_staff\', staff_id=s.id) }}" onsubmit="return confirm(\'Delete {{ s.name }}?\')">\n            <button class="btn btn-danger btn-sm" type="submit">🗑</button>\n          </form>\n        </td>\n      </tr>\n      <tr id="staff-form-{{ s.id }}" style="display:none"><td colspan="7">\n        {% include "_staff_form.html" with context %}\n      </td></tr>\n      {% endfor %}\n    </table></div>\n    {% endif %}\n  </div>\n\n{% elif tab == \'custom\' %}\n  <div class="panel">\n    <div class="panel-title">📩 Custom Requests</div>\n    {% if requests|length == 0 %}\n      <div class="empty-state">No requests found.</div>\n    {% else %}\n    <div style="overflow-x:auto"><table class="data">\n      <tr><th>Customer</th><th>Phone</th><th>Destination</th><th>People</th><th>Notes</th><th>Status</th><th>Price</th><th></th></tr>\n      {% for r in requests %}\n      <tr>\n        <td>{{ r.customer_name }}</td><td>{{ r.phone }}</td><td>{{ r.destination }}</td><td>{{ r.num_people }}</td>\n        <td>{{ r.notes }}</td><td><span class="tag {{ r.status|lower }}">{{ r.status }}</span></td>\n        <td class="mono">{{ r.proposed_price|money if r.proposed_price else \'-\' }}</td>\n        <td class="row" style="gap:6px">\n          {% if r.status == \'Pending\' %}\n          <button class="btn btn-success btn-sm" type="button" onclick="document.getElementById(\'prop-{{ r.id }}\').style.display=\'table-row\'">💡 Propose</button>\n          <form method="POST" action="{{ url_for(\'delete_custom_request\', req_id=r.id) }}" onsubmit="return confirm(\'Delete this request from {{ r.customer_name }}?\')">\n            <button class="btn btn-danger btn-sm" type="submit">🗑</button>\n          </form>\n          {% endif %}\n        </td>\n      </tr>\n      {% if r.status == \'Pending\' %}\n      <tr id="prop-{{ r.id }}" style="display:none"><td colspan="8">\n        <form method="POST" action="{{ url_for(\'propose_custom\', req_id=r.id) }}" class="row" style="gap:8px; background:#f8fafc; padding:12px; border-radius:8px;">\n          <div class="field grow"><label>Total Cost (৳)</label><input type="number" name="cost"></div>\n          <div class="field grow"><label>Start Date</label><input type="date" name="start_date"></div>\n          <div class="field grow"><label>End Date</label><input type="date" name="end_date"></div>\n          <button class="btn btn-success btn-sm" type="submit">✅ Send Proposal</button>\n        </form>\n      </td></tr>\n      {% endif %}\n      {% endfor %}\n    </table></div>\n    {% endif %}\n  </div>\n\n{% elif tab == \'reports\' %}\n  <div class="panel">\n    <div class="panel-title">📊 System Overview</div>\n    <div class="stat-cards">\n      <div class="stat-card border-teal"><div class="num">{{ total_b }}</div><div class="lbl">Total Bookings</div></div>\n      <div class="stat-card border-success"><div class="num">{{ confirmed }}</div><div class="lbl">Confirmed</div></div>\n      <div class="stat-card border-danger"><div class="num">{{ cancelled }}</div><div class="lbl">Cancelled</div></div>\n      <div class="stat-card border-warning"><div class="num">{{ pending }}</div><div class="lbl">Pending</div></div>\n      <div class="stat-card border-teal"><div class="num mono">{{ revenue|money }}</div><div class="lbl">Revenue</div></div>\n      <div class="stat-card border-teal"><div class="num">{{ total_t }}</div><div class="lbl">Tours</div></div>\n    </div>\n    <div class="panel-title" style="margin-top:20px">Top 5 Destinations (Confirmed)</div>\n    {% if top|length == 0 %}\n      <div class="empty-state">Not enough data for charts.</div>\n    {% else %}\n    <div class="bars">\n      {% for place, cnt in top %}\n      <div class="bar-col">\n        <div class="bar-val">{{ cnt }}</div>\n        <div class="bar" style="height:{{ (cnt/maxc*100)|round(0)|int }}%"></div>\n        <div class="bar-lbl">{{ place }}</div>\n      </div>\n      {% endfor %}\n    </div>\n    {% endif %}\n  </div>\n\n{% elif tab == \'users\' %}\n  <div class="panel">\n    <div class="panel-title">🔑 Users</div>\n    {% if users|length == 0 %}\n      <div class="empty-state">No users found.</div>\n    {% else %}\n    <div style="overflow-x:auto"><table class="data">\n      <tr><th>Username</th><th>Role</th><th>Email</th><th>Mobile</th><th></th></tr>\n      {% for u in users %}\n      <tr>\n        <td>{{ u.username }}</td>\n        <td><span class="tag {{ \'cancelled\' if u.role==\'admin\' else (\'ok\' if u.role==\'staff\' else \'proposed\') }}">{{ u.role }}</span></td>\n        <td>{{ u.email or \'—\' }}</td><td>{{ u.mobile or \'—\' }}</td>\n        <td class="row" style="gap:6px">\n          {% if u.username != cur_user.username %}\n          <button class="btn btn-warning btn-sm" type="button" onclick="document.getElementById(\'reset-{{ u.username }}\').style.display=\'table-row\'">🔑 Reset</button>\n          <form method="POST" action="{{ url_for(\'delete_user\', username=u.username) }}" onsubmit="return confirm(\'Delete {{ u.username }}?\')">\n            <button class="btn btn-danger btn-sm" type="submit">🗑</button>\n          </form>\n          {% endif %}\n        </td>\n      </tr>\n      <tr id="reset-{{ u.username }}" style="display:none"><td colspan="5">\n        <form method="POST" action="{{ url_for(\'reset_password\', username=u.username) }}" class="row" style="gap:8px; background: #f8fafc; padding:12px; border-radius: 8px;">\n          <input type="password" name="new_password" placeholder="New password" class="grow">\n          <button class="btn btn-warning btn-sm" type="submit">Reset</button>\n        </form>\n      </td></tr>\n      {% endfor %}\n    </table></div>\n    {% endif %}\n  </div>\n\n{% elif tab == \'profile\' %}\n  {% include "_profile.html" %}\n{% endif %}\n\n</div>\n</div>\n</div>\n\n<script>\n(function(){\n  var AUTO_REFRESH_SECONDS = 45;\n  setInterval(function(){\n    var el = document.activeElement;\n    var typing = el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT");\n    if (!typing) { window.location.reload(); }\n  }, AUTO_REFRESH_SECONDS * 1000);\n})();\n</script>\n{% endblock %}\n',
'login.html': '{% extends "base.html" %}\n{% block title %}Login — TripNest Pro{% endblock %}\n{% block body %}\n<div class="hero-3d-wrap">\n  <div class="hero-orb hero-orb-1"></div>\n  <div class="hero-orb hero-orb-2"></div>\n  <div class="hero-float hero-float-1">🏝️</div>\n  <div class="hero-float hero-float-2">✈️</div>\n  <div class="hero-float hero-float-3">🗺️</div>\n  <div class="hero-float hero-float-4">🧳</div>\n\n  <div class="auth-box subtle-card">\n    <h2>🔐 Welcome Back</h2>\n      <div class="modal-sub">Please enter your credentials</div>\n      <div class="divider"></div>\n      <form method="POST" autocomplete="off">\n        <div class="field"><label>Username</label><input type="text" name="username" autocomplete="off" required></div>\n        <div class="field"><label>Password</label><input type="password" name="password" autocomplete="off" required></div>\n        <button class="btn btn-teal" type="submit">Login</button>\n      </form>\n      <div style="text-align:center;margin-top:12px">\n        <a href="{{ url_for(\'forgot_password\') }}" style="color:var(--coral);font-size:13px;font-weight:600">Forgot password?</a>\n      </div>\n      <div style="text-align:center;margin-top:10px">\n        <a href="{{ url_for(\'landing\') }}" style="color:var(--sand-dim);font-size:13px">← Back to home</a>\n      </div>\n  </div>\n</div>\n{% endblock %}\n',
'forgot_password.html': '{% extends "base.html" %}\n{% block title %}Reset Password — TripNest Pro{% endblock %}\n{% block body %}\n<div class="hero-3d-wrap">\n  <div class="hero-orb hero-orb-1"></div>\n  <div class="hero-orb hero-orb-2"></div>\n  <div class="hero-float hero-float-1">🏝️</div>\n  <div class="hero-float hero-float-2">✈️</div>\n  <div class="hero-float hero-float-3">🗺️</div>\n  <div class="hero-float hero-float-4">🧳</div>\n\n  <div class="auth-box subtle-card">\n    <h2>🔑 Reset Password</h2>\n      <div class="modal-sub">Verify your identity, then set a new password</div>\n      <div class="divider"></div>\n      <form method="POST" autocomplete="off">\n        <div class="field"><label>Username</label><input type="text" name="username" autocomplete="off" required value="{{ request.form.username or \'\' }}"></div>\n        <div class="field"><label>Registered Email</label><input type="email" name="email" autocomplete="off" required value="{{ request.form.email or \'\' }}"></div>\n        <div class="field"><label>New Password</label><input type="password" name="new_password" autocomplete="new-password" required minlength="6"></div>\n        <div class="field"><label>Confirm New Password</label><input type="password" name="confirm_password" autocomplete="new-password" required minlength="6"></div>\n        <button class="btn btn-coral" type="submit">🔓 Reset Password</button>\n      </form>\n      <div style="text-align:center;margin-top:16px">\n        <a href="{{ url_for(\'login\') }}" style="color:var(--sand-dim);font-size:13px">← Back to login</a>\n      </div>\n  </div>\n</div>\n{% endblock %}\n',
'_profile.html': '<div class="panel" style="max-width:520px">\n  <div class="panel-title">👤 User Profile</div>\n  <form method="POST" action="{{ url_for(\'save_profile\') }}">\n    <div class="field"><label>Email Address</label><input type="email" name="email" value="{{ cur_user.email or \'\' }}"></div>\n    <div class="field"><label>Mobile Number</label><input type="tel" name="mobile" value="{{ cur_user.mobile or \'\' }}"></div>\n    <div class="field"><label>New Password (optional)</label><input type="password" name="password"></div>\n    <button class="btn btn-success" type="submit">💾 Save Changes</button>\n  </form>\n</div>\n',
'customer_dashboard.html': '{% extends "base.html" %}\n{% block title %}Customer — TripNest Pro{% endblock %}\n{% block body %}\n<div class="dashboard-container">\n<div class="sidebar">\n  <div class="sidebar-brand">\n    <div class="avatar-tn">TN</div>\n    <div>\n      <div class="brand-name">TripNest Pro</div>\n      <div class="brand-sub">Customer Lounge</div>\n    </div>\n  </div>\n  <div class="tabs-vertical">\n    <a class="tab-link {{ \'active\' if tab==\'search\' }}" href="{{ url_for(\'customer_dashboard\', tab=\'search\') }}">📅 Search by Date</a>\n    <a class="tab-link {{ \'active\' if tab==\'all\' }}" href="{{ url_for(\'customer_dashboard\', tab=\'all\') }}">🌎 All Destinations</a>\n    <a class="tab-link {{ \'active\' if tab==\'mine\' }}" href="{{ url_for(\'customer_dashboard\', tab=\'mine\') }}">🎒 My Bookings</a>\n    <a class="tab-link {{ \'active\' if tab==\'custom\' }}" href="{{ url_for(\'customer_dashboard\', tab=\'custom\') }}">📝 Custom Tour</a>\n    <a class="tab-link {{ \'active\' if tab==\'profile\' }}" href="{{ url_for(\'customer_dashboard\', tab=\'profile\') }}">⚙️ Profile Settings</a>\n  </div>\n  <div class="sidebar-footer">\n    <div class="connected-db">● Connected to tripnest.db</div>\n  </div>\n</div>\n<div class="main-content">\n<div class="topbar">\n  <div>\n    <div class="tour-ops-tag">CUSTOMER ACCESS</div>\n    <div class="main-title">Explore and Book Packages</div>\n    <div class="main-subtitle">Premium Tour Management — Bangladesh &amp; Beyond</div>\n  </div>\n  <div class="row" style="gap:12px">\n    <span class="live-data-tag"><span class="live-dot"></span>Active Portal · Auto Refresh</span>\n    <a class="btn btn-outline btn-sm" href="{{ url_for(\'logout\') }}">🚪 Logout ({{ cur_user.username }})</a>\n  </div>\n</div>\n<div class="content">\n\n  \n  <div class="banner-3d" style="background-image:url(\'{{ banner_image }}\')">\n    <div class="banner-3d-overlay"></div>\n    <div class="banner-3d-inner">\n      <div class="banner-tag">INVENTORY PULSE</div>\n      <h2> open_seats  open seats across  departures  departures.</h2>\n      <p> reserved_pct % of the current inventory is already reserved.</p>\n    </div>\n  </div>\n\n{% macro tour_table(tours) %}\n  {% if tours|length == 0 %}\n    <div class="empty-state">No tours found.</div>\n  {% else %}\n  <div style="overflow-x:auto">\n  <table class="data">\n    <tr><th>Tour</th><th>Destination</th><th>Start</th><th>End</th><th>Duration</th><th>Seats</th><th>Cost</th><th>Status</th><th></th></tr>\n    {% for t in tours %}\n    <tr>\n      <td><b>{{ t.place_name }}</b><br><span style="color:var(--sand-dim);font-size:12px">{{ t.description or \'\' }}</span></td>\n      <td>{{ t.destination }}</td><td>{{ t.tour_start_date }}</td><td>{{ t.tour_end_date }}</td>\n      <td>{{ t.duration }}</td><td>{{ t.available_seats }}/{{ t.total_seats }}</td><td class="mono">{{ t.total_cost|money }}</td>\n      <td>\n        {% if t.available_seats <= 0 %}<span class="tag full">🔴 Full</span>\n        {% elif t.available_seats <= 3 %}<span class="tag low">🟡 {{ t.available_seats }} left</span>\n        {% else %}<span class="tag ok">🟢 {{ t.available_seats }} open</span>{% endif %}\n      </td>\n      <td>\n        <button class="btn btn-coral btn-sm" type="button" onclick="document.getElementById(\'book-modal-{{ t.id }}\').style.display=\'flex\'" {{ \'disabled\' if t.available_seats<=0 }}>Book</button>\n      </td>\n    </tr>\n    {% endfor %}\n  </table></div>\n\n  {% for t in tours %}\n  <div class="tn-modal-overlay" id="book-modal-{{ t.id }}">\n    <div class="tn-modal-box panel">\n      <div class="panel-title">🏝 Book: {{ t.place_name }}</div>\n      <form method="POST" action="{{ url_for(\'book_tour\', tour_id=t.id) }}" onsubmit="return tnValidateBooking(this)">\n        <div class="row" style="gap:12px">\n          <div class="field grow"><label>Phone Number</label><input type="tel" name="phone" placeholder="01xxxxxxxxx" required></div>\n          <div class="field" style="width:110px"><label>People</label><input type="number" name="people" min="1" max="{{ t.available_seats }}" value="1" required class="tn-people" data-base="{{ t.total_cost }}"></div>\n        </div>\n        <div class="field" style="background:#f8fafc;border-radius:8px;padding:10px;margin-bottom:8px">\n          <label>🍽 Food Menu Included</label>\n          <div class="row" style="gap:10px;align-items:flex-start">\n            <img src="{{ t.food_image_url or DEFAULT_FOOD_IMAGE }}" alt="Food" style="width:70px;height:56px;object-fit:cover;border-radius:8px;flex-shrink:0">\n            <div style="font-size:13px;color:var(--text-main)">\n              <div>🌅 <b>Breakfast:</b> {{ t.food_breakfast or \'Tea, snacks, bread, omelet etc\' }}</div>\n              <div>☀️ <b>Lunch:</b> {{ t.food_lunch or \'Tea, Rice, Curry item or buffet\' }}</div>\n              <div>🌙 <b>Dinner:</b> {{ t.food_dinner or \'Tea, Rice, Curry item or buffet\' }}</div>\n            </div>\n          </div>\n        </div>\n        <div class="field">\n          <label>Hotel &amp; Room (optional)</label>\n          {% set t_hotels = hotels_for_destination(hotel_rooms, t.destination) %}\n          <div class="row" style="gap:10px;align-items:flex-start">\n            <select name="hotel_room_id" class="tn-hotel-select grow">\n              <option value="" data-price="0" data-image="">-- No hotel needed --</option>\n              {% for h in t_hotels %}\n              <option value="{{ h.id }}" data-price="{{ h.price_per_night }}" data-image="{{ room_image(h) }}" {{ \'disabled\' if h.available_rooms<=0 }}>{{ h.hotel_name }} ({{ h.location }}) — {{ h.room_type }} — {{ h.price_per_night|money }}/night{{ \' [FULL]\' if h.available_rooms<=0 else \'\' }}</option>\n              {% endfor %}\n            </select>\n            <img class="tn-hotel-preview" src="" alt="Selected room" style="width:80px;height:64px;object-fit:cover;border-radius:8px;border:1px solid var(--border-dark);display:none;flex-shrink:0">\n          </div>\n          {% if t_hotels|length %}\n          <div class="row" style="gap:8px;flex-wrap:wrap;margin-top:8px">\n            {% for h in t_hotels %}\n            <div style="text-align:center">\n              <img src="{{ room_image(h) }}" alt="{{ h.room_type }}" title="{{ h.hotel_name }} — {{ h.room_type }}" style="width:64px;height:50px;object-fit:cover;border-radius:6px;border:1px solid var(--border-dark)">\n              <div style="font-size:10px;color:var(--sand-dim);max-width:64px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ h.room_type }}</div>\n            </div>\n            {% endfor %}\n          </div>\n          {% else %}\n          <div style="font-size:12px;color:var(--sand-dim);margin-top:6px">No hotel rooms available for {{ t.destination }} yet.</div>\n          {% endif %}\n        </div>\n        <div class="field">\n          <label>Bus (optional)</label>\n          {% set t_buses = buses_for_destination(buses, t.destination) %}\n          <select name="bus_id" class="tn-bus-select" data-tour-id="{{ t.id }}">\n            <option value="" data-price="0">-- No bus needed --</option>\n            {% for bu in t_buses %}\n            <option value="{{ bu.id }}" data-price="{{ bu.price_per_seat }}" {{ \'disabled\' if bu.available_seats<=0 }}>{{ bu.operator_name }} ({{ bu.bus_type }}) {{ bu.route or \'\' }} — {{ bu.price_per_seat|money }}/seat{{ \' [FULL]\' if bu.available_seats<=0 else \'\' }}</option>\n            {% endfor %}\n          </select>\n          {% if not t_buses|length %}\n          <div style="font-size:12px;color:var(--sand-dim);margin-top:6px">No bus available for {{ t.destination }} yet.</div>\n          {% endif %}\n        </div>\n        <input type="hidden" name="seat_numbers" class="tn-seat-input" value="">\n        <div class="tn-seatmap-wrap" style="display:none;margin-top:10px">\n          <div class="tn-seatmap-header">\n            <span>🚌 Select your seat(s) — <span class="tn-seat-count-label">0</span>/<span class="tn-people-echo3">1</span> selected</span>\n            <span class="tn-seatmap-legend"><i class="tn-legend-dot tn-legend-green"></i>Available <i class="tn-legend-dot tn-legend-red"></i>Booked <i class="tn-legend-dot tn-legend-blue"></i>Selected</span>\n          </div>\n          <div class="tn-bus-shape">\n            <div class="tn-driver-row">🚗 Driver</div>\n            <div class="tn-seatmap-grid"></div>\n          </div>\n        </div>\n        <div class="tn-price-box" style="margin-top:10px;background:#f8fafc;padding:10px;border-radius:8px">\n          <div class="tn-price-line"><span>Tour package (x <span class="tn-people-echo">1</span>)</span><span class="tn-line-tour">{{ t.total_cost|money }}</span></div>\n          <div class="tn-price-line"><span>Hotel room</span><span class="tn-line-hotel">৳0.00</span></div>\n          <div class="tn-price-line"><span>Bus (x <span class="tn-people-echo2">1</span>)</span><span class="tn-line-bus">৳0.00</span></div>\n          <div class="tn-price-total"><span>Total</span><span class="tn-line-total">{{ t.total_cost|money }}</span></div>\n        </div>\n        <div class="row" style="gap:8px;margin-top:14px">\n          <button class="btn btn-coral" type="submit">✅ Confirm Booking</button>\n          <button class="btn btn-outline" type="button" onclick="document.getElementById(\'book-modal-{{ t.id }}\').style.display=\'none\'">Cancel</button>\n        </div>\n      </form>\n    </div>\n  </div>\n  {% endfor %}\n  {% endif %}\n{% endmacro %}\n\n{% if tab == \'search\' %}\n  <div class="panel">\n    <div class="panel-title">📅 Search Tours by Date</div>\n    <form method="GET" class="row" style="margin-bottom: 15px;">\n      <input type="hidden" name="tab" value="search">\n      <input type="date" name="date" value="{{ search_date }}" style="max-width:200px">\n      <button class="btn btn-teal btn-sm" type="submit">🔍 Search</button>\n      <a class="btn btn-outline btn-sm" href="{{ url_for(\'customer_dashboard\', tab=\'search\') }}">🔄 View All</a>\n    </form>\n    <div style="color:var(--teal);margin:10px 0;font-size:13px">\n      {% if search_date %}\n        {% if tours|length %}📅 Found {{ tours|length }} tour(s) on \'{{ search_date }}\'.{% else %}❌ No tours found on \'{{ search_date }}\'.{% endif %}\n      {% else %}Showing all tours — {{ tours|length }} total.{% endif %}\n    </div>\n    {{ tour_table(tours) }}\n  </div>\n\n{% elif tab == \'all\' %}\n  <div class="panel">\n    <div class="panel-title">🌎 All Tours</div>\n    <form method="GET" class="row" style="margin-bottom:15px">\n      <input type="hidden" name="tab" value="all">\n      <input class="search-input" style="max-width:260px" type="text" name="q" placeholder="🔍 Search..." value="{{ keyword }}">\n      <button class="btn btn-teal btn-sm" type="submit">Search</button>\n    </form>\n    {{ tour_table(tours) }}\n  </div>\n\n{% elif tab == \'mine\' %}\n  <div class="panel">\n    <div class="panel-title">🎒 My Bookings</div>\n    {% if bookings|length == 0 %}\n      <div class="empty-state">No bookings yet।</div>\n    {% else %}\n    <div style="overflow-x:auto">\n    <table class="data">\n      <tr><th>ID</th><th>Tour</th><th>Hotel/Room</th><th>Bus</th><th>Date</th><th>Cost</th><th>Status</th><th>Payment</th><th>Guide</th><th></th></tr>\n      {% for b in bookings %}\n      <tr>\n        <td class="mono">#{{ b.id }}</td><td>{{ b.tour_place }}</td>\n        <td>{{ b.hotel_name or \'—\' }}</td>\n        <td>{{ (b.bus_operator + \' (\' + b.bus_type + \')\') if b.bus_operator else \'—\' }}</td>\n        <td>{{ b.booking_date }}</td>\n        <td class="mono">{{ b.total_price|money }}</td>\n        <td><span class="tag {{ b.status|lower }}">{{ b.status }}</span></td>\n        <td><span class="tag {{ b.payment_status|lower }}">{{ b.payment_status }}</span></td>\n        <td>{{ b.assigned_staff }}</td>\n        <td class="row" style="gap:6px">\n          {% if b.status == \'Pending\' %}\n          <form method="POST" action="{{ url_for(\'cancel_booking\', booking_id=b.id) }}" onsubmit="return confirm(\'Cancel this booking?\')">\n            <button class="btn btn-danger btn-sm" type="submit">Cancel</button>\n          </form>\n          {% endif %}\n          {% if b.status == \'Confirmed\' and b.payment_status != \'Paid\' %}\n          <form method="POST" action="{{ url_for(\'initiate_payment\', booking_id=b.id) }}" class="row" style="gap:4px" onsubmit="return confirm(\'Proceed to SSLCommerz to pay {{ b.total_price|money }} for this booking?\')">\n            <select name="payment_channel" class="search-input" style="padding:4px 6px;font-size:12px;max-width:170px" title="Choose how you want to pay">\n              <option value="">💳 Any method</option>\n              <option value="internetbank">🏦 Internet Banking (bank)</option>\n              <option value="mobilebank">📱 Mobile Banking (bKash/Nagad/Rocket)</option>\n              <option value="mastercard,visacard,amexcard">💳 Card (Visa/Master/Amex)</option>\n            </select>\n            <button class="btn btn-success btn-sm" type="submit">Pay Now</button>\n          </form>\n          {% endif %}\n          {% if b.status == \'Confirmed\' %}\n          <button class="btn btn-warning btn-sm" type="button" onclick="document.getElementById(\'rev-{{ b.id }}\').style.display=\'block\'">⭐ Review</button>\n          {% endif %}\n        </td>\n      </tr>\n      {% if b.status == \'Confirmed\' %}\n      <tr id="rev-{{ b.id }}" style="display:none">\n        <td colspan="10">\n          <form method="POST" action="{{ url_for(\'submit_review\', booking_id=b.id) }}" class="row" style="gap:10px; background:#f8fafc; padding:12px; border-radius:8px;">\n            <select name="rating">{% for n in [5,4,3,2,1] %}<option value="{{ n }}">{{ n }} ★</option>{% endfor %}</select>\n            <input type="text" name="comment" placeholder="Your comment..." class="grow">\n            <button class="btn btn-success btn-sm" type="submit">Submit Review</button>\n          </form>\n        </td>\n      </tr>\n      {% endif %}\n      {% endfor %}\n    </table></div>\n    {% endif %}\n  </div>\n\n{% elif tab == \'custom\' %}\n  <div class="panel">\n    <div class="panel-title">📝 New Custom Tour Request</div>\n    <form method="POST" action="{{ url_for(\'submit_custom\') }}" class="row">\n      <div class="field grow"><label>Destination</label><input type="text" name="destination"></div>\n      <div class="field" style="width:110px"><label>People</label><input type="number" name="people"></div>\n      <div class="field grow"><label>Phone</label><input type="tel" name="phone"></div>\n      <div class="field grow"><label>Notes (optional)</label><input type="text" name="notes"></div>\n      <button class="btn btn-teal" type="submit">📤 Submit Request</button>\n    </form>\n  </div>\n  <div class="panel">\n    <div class="panel-title">My Requests</div>\n    {% if requests|length == 0 %}\n      <div class="empty-state">No requests found.</div>\n    {% else %}\n    <div style="overflow-x:auto">\n    <table class="data">\n      <tr><th>Destination</th><th>People</th><th>Status</th><th>Price</th><th>Start</th><th>End</th><th></th></tr>\n      {% for r in requests %}\n      <tr>\n        <td>{{ r.destination }}</td><td>{{ r.num_people }}</td>\n        <td><span class="tag {{ r.status|lower }}">{{ r.status }}</span></td>\n        <td class="mono">{{ r.proposed_price|money if r.proposed_price else \'-\' }}</td>\n        <td>{{ r.proposed_start_date or \'-\' }}</td><td>{{ r.proposed_end_date or \'-\' }}</td>\n        <td>\n          {% if r.status == \'Proposed\' %}\n          <form method="POST" action="{{ url_for(\'accept_proposal\', req_id=r.id) }}" onsubmit="return confirm(\'Confirm this custom tour?\')">\n            <button class="btn btn-success btn-sm" type="submit">Accept & Book</button>\n          </form>\n          {% endif %}\n        </td>\n      </tr>\n      {% endfor %}\n    </table></div>\n    {% endif %}\n  </div>\n\n{% elif tab == \'profile\' %}\n  {% include "_profile.html" %}\n{% endif %}\n\n</div>\n</div>\n</div>\n<script>\nfunction tnValidateBooking(form){\n  var phoneInput = form.querySelector(\'input[name=phone]\');\n  var phone = phoneInput.value.trim();\n  if(!/^\\d+$/.test(phone) || phone.length < 10){ alert(\'Please enter a valid phone number (at least 10 digits).\'); return false; }\n  var busSel = form.querySelector(\'.tn-bus-select\');\n  if (busSel && busSel.value) {\n    var seatInput = form.querySelector(\'.tn-seat-input\');\n    var seatVals = seatInput.value ? seatInput.value.split(\',\').filter(Boolean) : [];\n    var peopleVal = parseInt(form.querySelector(\'.tn-people\').value || \'1\', 10);\n    if (seatVals.length !== peopleVal) { alert(\'Please select exactly \' + peopleVal + \' seat(s) on the bus seat map.\'); return false; }\n  }\n  var totalText = form.querySelector(\'.tn-line-total\').textContent;\n  return confirm(\'Total cost: \' + totalText + \'\\nPhone: \' + phone + \'\\n\\nConfirm booking?\');\n}\nfunction tnRecalcModal(modal){\n  var peopleInput = modal.querySelector(\'.tn-people\');\n  var people = parseInt(peopleInput.value || \'1\', 10);\n  if(isNaN(people) || people < 1) people = 1;\n  var base = parseFloat(peopleInput.dataset.base || \'0\');\n  var hotelSel = modal.querySelector(\'.tn-hotel-select\');\n  var busSel = modal.querySelector(\'.tn-bus-select\');\n  var hotelPrice = parseFloat(hotelSel.options[hotelSel.selectedIndex].dataset.price || \'0\');\n  var busPrice = parseFloat(busSel.options[busSel.selectedIndex].dataset.price || \'0\');\n  var tourTotal = base * people;\n  var busTotal = busPrice * people;\n  var grand = tourTotal + hotelPrice + busTotal;\n  var echoes = modal.querySelectorAll(\'.tn-people-echo, .tn-people-echo2, .tn-people-echo3\');\n  for (var i=0; i<echoes.length; i++){ echoes[i].textContent = people; }\n  modal.querySelector(\'.tn-line-tour\').textContent = \'৳\' + tourTotal.toFixed(2);\n  modal.querySelector(\'.tn-line-hotel\').textContent = \'৳\' + hotelPrice.toFixed(2);\n  modal.querySelector(\'.tn-line-bus\').textContent = \'৳\' + busTotal.toFixed(2);\n  modal.querySelector(\'.tn-line-total\').textContent = \'৳\' + grand.toFixed(2);\n}\ndocument.addEventListener(\'input\', function(e){\n  var modal = e.target.closest(\'.tn-modal-overlay\');\n  if (modal) tnRecalcModal(modal);\n});\nfunction tnRenderSeatMap(modal, data){\n  var grid = modal.querySelector(".tn-seatmap-grid");\n  var wrap = modal.querySelector(".tn-seatmap-wrap");\n  grid.innerHTML = "";\n  data.seats.forEach(function(s){\n    if ((s.number - 1) % 4 === 2) {\n      var aisle = document.createElement("span");\n      aisle.className = "tn-seat-aisle";\n      grid.appendChild(aisle);\n    }\n    var btn = document.createElement("button");\n    btn.type = "button";\n    btn.className = "tn-seat " + (s.booked ? "tn-seat-booked" : "tn-seat-available");\n    btn.textContent = s.number;\n    btn.disabled = s.booked;\n    btn.dataset.seat = s.number;\n    btn.title = s.booked ? "Seat " + s.number + " - already booked" : "Seat " + s.number + " - available";\n    btn.onclick = function(){ tnToggleSeat(modal, btn); };\n    grid.appendChild(btn);\n  });\n  wrap.style.display = "block";\n  tnSyncSeatInput(modal);\n}\nfunction tnToggleSeat(modal, btn){\n  var people = parseInt((modal.querySelector(".tn-people").value || "1"), 10);\n  if(isNaN(people) || people < 1) people = 1;\n  if(btn.classList.contains("tn-seat-selected")){\n    btn.classList.remove("tn-seat-selected");\n  } else {\n    var selectedCount = modal.querySelectorAll(".tn-seat-selected").length;\n    if(selectedCount >= people){\n      alert("You can only select " + people + " seat(s). Increase the People count to select more.");\n      return;\n    }\n    btn.classList.add("tn-seat-selected");\n  }\n  tnSyncSeatInput(modal);\n}\nfunction tnSyncSeatInput(modal){\n  var seatBtns = modal.querySelectorAll(".tn-seat-selected");\n  var seats = Array.prototype.map.call(seatBtns, function(b){ return b.dataset.seat; });\n  var input = modal.querySelector(".tn-seat-input");\n  if (input) input.value = seats.join(",");\n  var label = modal.querySelector(".tn-seat-count-label");\n  if (label) label.textContent = seats.length;\n}\nfunction tnLoadSeatMap(modal, busId){\n  var wrap = modal.querySelector(".tn-seatmap-wrap");\n  var input = modal.querySelector(".tn-seat-input");\n  if(!busId){\n    wrap.style.display = "none";\n    if (input) input.value = "";\n    modal.querySelector(".tn-seatmap-grid").innerHTML = "";\n    return;\n  }\n  fetch("/api/bus/" + busId + "/seats").then(function(r){ return r.json(); }).then(function(data){\n    tnRenderSeatMap(modal, data);\n  });\n}\nfunction tnUpdateHotelPreview(modal, selectEl){\n  var img = modal.querySelector(".tn-hotel-preview");\n  if (!img) return;\n  var opt = selectEl.options[selectEl.selectedIndex];\n  var src = opt ? opt.dataset.image : "";\n  if (src) { img.src = src; img.style.display = "inline-block"; }\n  else { img.removeAttribute("src"); img.style.display = "none"; }\n}\ndocument.addEventListener("change", function(e){\n  var modal = e.target.closest(".tn-modal-overlay");\n  if (!modal) return;\n  if (e.target.classList.contains("tn-bus-select")) {\n    tnLoadSeatMap(modal, e.target.value);\n  }\n  if (e.target.classList.contains("tn-hotel-select")) {\n    tnUpdateHotelPreview(modal, e.target);\n  }\n  if (e.target.classList.contains("tn-people")) {\n    var selected = modal.querySelectorAll(".tn-seat-selected");\n    selected.forEach(function(b){ b.classList.remove("tn-seat-selected"); });\n    tnSyncSeatInput(modal);\n  }\n  tnRecalcModal(modal);\n});\n</script>\n\n<script>\n(function(){\n  var AUTO_REFRESH_SECONDS = 45;\n  setInterval(function(){\n    var el = document.activeElement;\n    var typing = el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT");\n    if (!typing) { window.location.reload(); }\n  }, AUTO_REFRESH_SECONDS * 1000);\n})();\n</script>\n{% endblock %}\n',
'register.html': '{% extends "base.html" %}\n{% block title %}Register — TripNest Pro{% endblock %}\n{% block body %}\n<div class="hero-3d-wrap">\n  <div class="hero-orb hero-orb-1"></div>\n  <div class="hero-orb hero-orb-2"></div>\n  <div class="hero-float hero-float-1">🏝️</div>\n  <div class="hero-float hero-float-2">✈️</div>\n  <div class="hero-float hero-float-3">🗺️</div>\n  <div class="hero-float hero-float-4">🧳</div>\n\n  <div class="auth-box subtle-card" style="max-width:520px">\n    <h2>✈ Join TripNest Pro</h2>\n      <div class="modal-sub">Create a new account</div>\n      <div class="divider"></div>\n      <div class="role-row">\n        <a class="role-pill {{ \'active\' if role==\'customer\' }}" href="{{ url_for(\'register\', role=\'customer\') }}">👤 Customer</a>\n        <a class="role-pill {{ \'active\' if role==\'staff\' }}" href="{{ url_for(\'register\', role=\'staff\') }}">🧳 Staff</a>\n        <a class="role-pill {{ \'active\' if role==\'admin\' }}" href="{{ url_for(\'register\', role=\'admin\') }}">🛡 Admin</a>\n      </div>\n      <form method="POST" autocomplete="off">\n        <input type="hidden" name="role" value="{{ role }}">\n        <div class="field"><label>Username *</label><input type="text" name="username" autocomplete="off" required></div>\n        <div class="field"><label>Email Address *</label><input type="email" name="email" autocomplete="off" required></div>\n        <div class="field"><label>Mobile Number *</label><input type="tel" name="mobile" autocomplete="off" required></div>\n        <div class="field"><label>Password *</label><input type="password" name="password" autocomplete="new-password" required></div>\n        <div class="field"><label>Confirm Password *</label><input type="password" name="confirm" autocomplete="new-password" required></div>\n\n        {% if role == \'staff\' %}\n        <div class="field"><label>Preferred Tour Place *</label>\n          <input type="text" name="staff_place" autocomplete="off" placeholder="Cox\'s Bazar, Sylhet, Dhaka...">\n        </div>\n        <div class="field"><label>Experience (years) *</label>\n          <input type="number" name="staff_exp" autocomplete="off" min="0" placeholder="0">\n        </div>\n        {% endif %}\n\n        {% if role == \'admin\' %}\n        <div class="field"><label>Admin Secret Key *</label>\n          <input type="password" name="secret" autocomplete="new-password" required>\n        </div>\n        {% endif %}\n        <button class="btn btn-coral" type="submit">Create Account</button>\n      </form>\n      <div style="text-align:center;margin-top:16px">\n        <a href="{{ url_for(\'landing\') }}" style="color:var(--sand-dim);font-size:13px">← Back to home</a>\n      </div>\n  </div>\n</div>\n{% endblock %}\n',
'_hotel_form.html': '{% set edit = h if h is defined else None %}\n<div class=\"panel\">\n  <div class=\"panel-title\">🏨 {{ \'Edit Hotel Room\' if edit else \'Add Hotel Room\' }}</div>\n  <form method=\"POST\" action=\"{{ url_for(\'save_hotel_room\') }}\">\n    <input type=\"hidden\" name=\"id\" value=\"{{ edit.id if edit else \'\' }}\">\n    <div class=\"row\" style=\"gap:12px\">\n      <div class=\"field grow\"><label>Hotel Name</label><input type=\"text\" name=\"hotel_name\" value=\"{{ edit.hotel_name if edit else \'\' }}\" required></div>\n      <div class=\"field grow\"><label>Location</label><input type=\"text\" name=\"location\" placeholder=\"Cox\'s Bazar, Sylhet...\" value=\"{{ edit.location if edit else \'\' }}\" required></div>\n    </div>\n    <div class=\"row\" style=\"gap:12px\">\n      <div class=\"field grow\"><label>Room Type</label>\n        <select name=\"room_type\">\n          {% for o in [\'Standard\',\'Deluxe\',\'Suite\',\'Family\',\'Executive\'] %}\n          <option {{ \'selected\' if edit and edit.room_type==o }}>{{ o }}</option>\n          {% endfor %}\n        </select>\n      </div>\n      <div class=\"field\" style=\"width:160px\"><label>Price/Night (৳)</label><input type=\"number\" name=\"price_per_night\" value=\"{{ edit.price_per_night if edit else \'\' }}\" required></div>\n      <div class=\"field\" style=\"width:140px\"><label>Total Rooms</label><input type=\"number\" name=\"total_rooms\" value=\"{{ edit.total_rooms if edit else \'\' }}\" required></div>\n    </div>\n    <div class=\"row\" style=\"gap:12px\">\n      <div class=\"field grow\"><label>🖼 Room Picture (Image URL, optional)</label><input type=\"url\" name=\"image_url\" placeholder=\"Leave blank to auto-use a Room Type picture\" value=\"{{ edit.image_url if edit and edit.image_url else \'\' }}\"></div>\n      <img src=\"{{ room_image(edit) if edit else DEFAULT_ROOM_IMAGE }}\" alt=\"Room preview\" style=\"width:90px;height:70px;object-fit:cover;border-radius:8px;border:1px solid var(--border-dark)\">\n    </div>\n    <div class=\"field\"><label>Description (optional)</label><textarea name=\"description\" rows=\"2\">{{ edit.description if edit else \'\' }}</textarea></div>\n    <button class=\"btn btn-success\" type=\"submit\">💾 Save Room</button>\n  </form>\n</div>\n',
'_bus_form.html': '{% set edit = bu if bu is defined else None %}\n<div class=\"panel\">\n  <div class=\"panel-title\">🚌 {{ \'Edit Bus\' if edit else \'Add Bus\' }}</div>\n  <form method=\"POST\" action=\"{{ url_for(\'save_bus\') }}\">\n    <input type=\"hidden\" name=\"id\" value=\"{{ edit.id if edit else \'\' }}\">\n    <div class=\"row\" style=\"gap:12px\">\n      <div class=\"field grow\"><label>Operator Name</label><input type=\"text\" name=\"operator_name\" value=\"{{ edit.operator_name if edit else \'\' }}\" required></div>\n      <div class=\"field grow\"><label>Route</label><input type=\"text\" name=\"route\" placeholder=\"Dhaka -> Cox\'s Bazar\" value=\"{{ edit.route if edit else \'\' }}\"></div>\n    </div>\n    <div class=\"row\" style=\"gap:12px\">\n      <div class=\"field\" style=\"width:150px\"><label>Bus Type</label>\n        <select name=\"bus_type\">\n          {% for o in [\'AC\',\'Non-AC\'] %}\n          <option {{ \'selected\' if edit and edit.bus_type==o }}>{{ o }}</option>\n          {% endfor %}\n        </select>\n      </div>\n      <div class=\"field\" style=\"width:160px\"><label>Price/Seat (৳)</label><input type=\"number\" name=\"price_per_seat\" value=\"{{ edit.price_per_seat if edit else \'\' }}\" required></div>\n      <div class=\"field\" style=\"width:140px\"><label>Total Seats</label><input type=\"number\" name=\"total_seats\" value=\"{{ edit.total_seats if edit else \'\' }}\" required></div>\n    </div>\n    <button class=\"btn btn-success\" type=\"submit\">💾 Save Bus</button>\n  </form>\n</div>\n',
'_tour_form.html': '{% set edit = t if t is defined else None %}\n<div class="panel">\n  <div class="panel-title">🏝 {{ \'Edit Tour Package\' if edit else \'Add Tour Package\' }}</div>\n  <form method="POST" action="{{ url_for(\'save_tour\') }}">\n    <input type="hidden" name="id" value="{{ edit.id if edit else \'\' }}">\n    <div class="row" style="gap:12px">\n      <div class="field grow"><label>Package/Place Name</label><input type="text" name="place_name" value="{{ edit.place_name if edit else \'\' }}" required></div>\n      <div class="field grow"><label>Destination</label><input type="text" name="destination" value="{{ edit.destination if edit else \'\' }}" required></div>\n    </div>\n    <div class="row" style="gap:12px">\n      <div class="field grow"><label>Duration Text (e.g. 3 Days 2 Nights)</label><input type="text" name="duration" value="{{ edit.duration if edit else \'\' }}"></div>\n      <div class="field" style="width:120px"><label>Total Seats</label><input type="number" name="seats" value="{{ edit.total_seats if edit else \'\' }}" required></div>\n    </div>\n    <div class="row" style="gap:12px">\n      <div class="field grow"><label>Start Date</label><input type="date" name="start_date" value="{{ edit.tour_start_date if edit else \'\' }}" required></div>\n      <div class="field grow"><label>End Date</label><input type="date" name="end_date" value="{{ edit.tour_end_date if edit else \'\' }}" required></div>\n    </div>\n    <div class="row" style="gap:12px">\n      <div class="field grow">\n        <label>🚌 Bus (ticket price)</label>\n        <select name="bus_id">\n          <option value="">-- No bus --</option>\n          {% for bu in buses %}\n          <option value="{{ bu.id }}" {{ \'selected\' if edit and edit.bus_id==bu.id }}>{{ bu.operator_name }} ({{ bu.bus_type }}) {{ bu.route or \'\' }} — {{ bu.price_per_seat|money }}/seat</option>\n          {% endfor %}\n        </select>\n      </div>\n      <div class="field grow">\n        <label>🏨 Hotel &amp; Room</label>\n        <select name="hotel_room_id">\n          <option value="">-- No hotel --</option>\n          {% for h in hotel_rooms %}\n          <option value="{{ h.id }}" {{ \'selected\' if edit and edit.hotel_room_id==h.id }}>{{ h.hotel_name }} ({{ h.location }}) — {{ h.room_type }} — {{ h.price_per_night|money }}/night</option>\n          {% endfor %}\n        </select>\n      </div>\n      <div class="field grow"><label>Estimated Food Cost (৳)</label><input type="number" name="food" value="{{ edit.food_cost if edit else \'\' }}"></div>\n    </div>\n    <div class="panel-title" style="font-size:14px;margin-top:6px">🍽 Food Menu (shown to customers)</div>\n    <div class="row" style="gap:12px">\n      <div class="field grow"><label>🖼 Food Picture (Image URL)</label><input type="url" name="food_image_url" placeholder="https://..." value="{{ edit.food_image_url if edit else DEFAULT_FOOD_IMAGE }}"></div>\n      <img src="{{ edit.food_image_url if edit and edit.food_image_url else DEFAULT_FOOD_IMAGE }}" alt="Food preview" style="width:90px;height:70px;object-fit:cover;border-radius:8px;border:1px solid var(--border-dark)">\n    </div>\n    <div class="row" style="gap:12px">\n      <div class="field grow"><label>🌅 Breakfast Menu</label><textarea name="food_breakfast" rows="2" placeholder="Tea, snacks, bread, omelet etc">{{ edit.food_breakfast if edit else \'\' }}</textarea></div>\n      <div class="field grow"><label>☀️ Lunch Menu</label><textarea name="food_lunch" rows="2" placeholder="Tea, Rice, Curry item or buffet">{{ edit.food_lunch if edit else \'\' }}</textarea></div>\n      <div class="field grow"><label>🌙 Dinner Menu</label><textarea name="food_dinner" rows="2" placeholder="Tea, Rice, Curry item or buffet">{{ edit.food_dinner if edit else \'\' }}</textarea></div>\n    </div>\n    <div class="field"><label>Description</label><textarea name="description" rows="3">{{ edit.description if edit else \'\' }}</textarea></div>\n    <button class="btn btn-success" type="submit">💾 Save Package</button>\n  </form>\n</div>\n',
'staff_dashboard.html': '{% extends "base.html" %}\n{% block title %}Staff Portal — TripNest Pro{% endblock %}\n{% block body %}\n<div class="dashboard-container">\n<div class="sidebar">\n  <div class="sidebar-brand">\n    <div class="avatar-tn">TN</div>\n    <div>\n      <div class="brand-name">TripNest Pro</div>\n      <div class="brand-sub">Guide Workspace</div>\n    </div>\n  </div>\n  {% if approval == \'Approved\' %}\n  <div class="tabs-vertical">\n    <a class="tab-link {{ \'active\' if tab==\'assigned\' }}" href="{{ url_for(\'staff_dashboard\', tab=\'assigned\') }}">🎒 Assigned Tours</a>\n    <a class="tab-link {{ \'active\' if tab==\'stats\' }}" href="{{ url_for(\'staff_dashboard\', tab=\'stats\') }}">📈 My Performance</a>\n    <a class="tab-link {{ \'active\' if tab==\'profile\' }}" href="{{ url_for(\'staff_dashboard\', tab=\'profile\') }}">⚙️ Profile</a>\n  </div>\n  {% endif %}\n  <div class="sidebar-footer">\n    <div class="connected-db">● Connected to tripnest.db</div>\n  </div>\n</div>\n<div class="main-content">\n<div class="topbar">\n  <div>\n    <div class="tour-ops-tag">STAFF ACCOUNT</div>\n    <div class="main-title">Welcome, {{ cur_user.username }}</div>\n    <div class="main-subtitle">Manage operations and assigned customer rosters.</div>\n  </div>\n  <div class="row" style="gap:12px">\n    <span class="live-data-tag"><span class="live-dot"></span>Staff Mode · Auto Refresh</span>\n    <a class="btn btn-outline btn-sm" href="{{ url_for(\'logout\') }}">🚪 Logout</a>\n  </div>\n</div>\n<div class="content">\n\n{% if approval != \'Approved\' %}\n  <div class="landing-card" style="margin:40px auto; max-width:500px; text-align:center;">\n    <h3>⏳ Account Pending Approval</h3>\n    <div class="divider"></div>\n    <p style="color:var(--sand-dim); font-size:14px; line-height:1.6">\n      Your staff account has been created successfully. Once the system admin reviews and approves it, you will be able to access the dashboard. Please wait.\n    </p>\n  </div>\n{% else %}\n\n  {% if tab == \'assigned\' %}\n    <div class="panel">\n      <div class="panel-title">🎒 Assigned Tour Rosters</div>\n      {% if bookings|length == 0 %}\n        <div class="empty-state">No tours have been assigned to you yet.</div>\n      {% else %}\n      <div style="overflow-x:auto"><table class="data">\n        <tr><th>Booking ID</th><th>Customer</th><th>Phone</th><th>Tour Package</th><th>Date</th><th>Payment Status</th></tr>\n        {% for b in bookings %}\n        <tr>\n          <td class="mono">#{{ b.id }}</td><td><b>{{ b.customer_name }}</b></td><td>{{ b.phone }}</td>\n          <td>{{ b.tour_place }}</td><td>{{ b.booking_date }}</td>\n          <td><span class="tag {{ b.payment_status|lower }}">{{ b.payment_status }}</span></td>\n        </tr>\n        {% endfor %}\n      </table></div>\n      {% endif %}\n    </div>\n\n  {% elif tab == \'stats\' %}\n    <div class="panel">\n      <div class="panel-title">📈 Roster Stats</div>\n      <div class="stat-cards">\n        <div class="stat-card border-teal"><div class="num">{{ total_assigned }}</div><div class="lbl">Assigned Bookings</div></div>\n        <div class="stat-card border-success"><div class="num">{{ paid_assigned }}</div><div class="lbl">Paid & Secured</div></div>\n      </div>\n    </div>\n\n  {% elif tab == \'profile\' %}\n    {% include "_profile.html" %}\n  {% endif %}\n\n{% endif %}\n\n</div>\n</div>\n</div>\n\n<script>\n(function(){\n  var AUTO_REFRESH_SECONDS = 45;\n  setInterval(function(){\n    var el = document.activeElement;\n    var typing = el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT");\n    if (!typing) { window.location.reload(); }\n  }, AUTO_REFRESH_SECONDS * 1000);\n})();\n</script>\n{% endblock %}\n',
'base.html': '<!DOCTYPE html>\n<html lang="bn">\n<head>\n<meta charset="UTF-8">\n<meta name="viewport" content="width=device-width, initial-scale=1.0">\n<title>{% block title %}TripNest Pro{% endblock %}</title>\n<link rel="preconnect" href="https://fonts.googleapis.com">\n<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;600&display=swap" rel="stylesheet">\n<link rel="stylesheet" href="{{ url_for(\'style_css\') }}">\n</head>\n<body>\n{% block body %}{% endblock %}\n\n{% with messages = get_flashed_messages(with_categories=true) %}\n  {% if messages %}\n    <div class="flash-wrap">\n      {% for category, msg in messages %}\n        <div class="toast {{ category }}">{{ msg }}</div>\n      {% endfor %}\n    </div>\n    <script>setTimeout(()=>document.querySelectorAll(\'.toast\').forEach(t=>t.remove()), 3200);</script>\n  {% endif %}\n{% endwith %}\n</body>\n</html>\n'
}

app.jinja_loader = DictLoader(TEMPLATES)
app.jinja_env.globals["DEFAULT_ROOM_IMAGE"] = DEFAULT_ROOM_IMAGE
app.jinja_env.globals["DEFAULT_FOOD_IMAGE"] = DEFAULT_FOOD_IMAGE
app.jinja_env.globals["room_image"] = room_image
app.jinja_env.globals["hotels_for_destination"] = hotels_for_destination
app.jinja_env.globals["buses_for_destination"] = buses_for_destination

# ==================================================================== CUSTOM DECORATORS / UTILS
def _valid_phone(phone):
    """True for a plausible phone number (at least 10 digits)."""
    if not phone:
        return False
    return len(re.sub(r"\D", "", phone)) >= 10


def _safe_int(value, default=0, minimum=None):
    try:
        result = int(str(value).strip())
    except (TypeError, ValueError):
        result = default
    if minimum is not None and result < minimum:
        result = minimum
    return result


def _ensure_bus_seats(bus):
    """Keep the BusSeat rows for a bus in sync with its total_seats.
    Creates any missing seat numbers and removes unbooked seats that are
    beyond the current total_seats (e.g. after the admin reduces capacity).
    Never removes a seat that is currently booked."""
    existing = {s.seat_number: s for s in BusSeat.query.filter_by(bus_id=bus.id).all()}
    for n in range(1, (bus.total_seats or 0) + 1):
        if n not in existing:
            db.session.add(BusSeat(bus_id=bus.id, seat_number=n, is_booked=False))
    for n, s in existing.items():
        if n > (bus.total_seats or 0) and not s.is_booked:
            db.session.delete(s)
    db.session.commit()


def current_user():
    if "username" in session:
        return User.query.filter_by(username=session["username"]).first()
    return None

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "username" not in session:
            flash("Please log in first.", "warning")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated_function

def role_required(role_name):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if "role" not in session or session["role"] != role_name:
                flash("Unauthorized access.", "danger")
                return redirect(url_for("login"))
            return f(*args, **kwargs)
        return decorated_function
    return decorator

# ==================================================================== ROUTES
@app.route("/")
def landing():
    has_admin = User.query.filter_by(role="admin").first() is not None
    total_tours = Tour.query.count()
    total_customers = User.query.filter_by(role="customer").count()
    total_bookings = Booking.query.count()
    return render_template("landing.html", has_admin=has_admin, admin_secret=ADMIN_SECRET,
                            total_tours=total_tours, total_customers=total_customers,
                            total_bookings=total_bookings)

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        u = User.query.filter_by(username=username).first()
        if u and u.check_password(password):
            session["username"] = u.username
            session["role"] = u.role
            flash(f"Welcome back, {u.username}!", "success")
            return redirect(url_for(f"{u.role}_dashboard"))
        flash("Invalid username or password.", "danger")
    return render_template("login.html")

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip()
        new_password = request.form.get("new_password", "").strip()
        confirm_password = request.form.get("confirm_password", "").strip()

        if not username or not email or not new_password or not confirm_password:
            flash("All fields are required.", "danger")
            return redirect(url_for("forgot_password"))

        if new_password != confirm_password:
            flash("New passwords do not match.", "danger")
            return redirect(url_for("forgot_password"))

        if len(new_password) < 6:
            flash("Password must be at least 6 characters.", "danger")
            return redirect(url_for("forgot_password"))

        u = User.query.filter_by(username=username).first()
        if not u or not u.email or u.email.strip().lower() != email.lower():
            flash("No matching account found for that username and email.", "danger")
            return redirect(url_for("forgot_password"))

        u.set_password(new_password)
        db.session.commit()
        flash("Password reset successful! Please login with your new password.", "success")
        return redirect(url_for("login"))

    return render_template("forgot_password.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    role = request.args.get("role", "customer")
    if role not in ["customer", "staff", "admin"]:
        role = "customer"

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip()
        mobile = request.form.get("mobile", "").strip()
        password = request.form.get("password", "").strip()
        confirm = request.form.get("confirm", "").strip()
        chosen_role = request.form.get("role", "customer")

        if not username or not password or not email or not mobile:
            flash("All fields are required.", "danger")
            return redirect(url_for("register", role=chosen_role))

        if password != confirm:
            flash("Passwords do not match.", "danger")
            return redirect(url_for("register", role=chosen_role))

        if len(password) < 6:
            flash("Password must be at least 6 characters.", "danger")
            return redirect(url_for("register", role=chosen_role))

        if User.query.filter_by(username=username).first():
            flash("Username already exists.", "danger")
            return redirect(url_for("register", role=chosen_role))

        if chosen_role == "admin":
            secret = request.form.get("secret", "").strip()
            if secret != ADMIN_SECRET:
                flash("Invalid Admin Secret Key.", "danger")
                return redirect(url_for("register", role="admin"))
            if User.query.filter_by(role="admin").first():
                flash("An admin account already exists.", "danger")
                return redirect(url_for("register", role="admin"))

        new_user = User(username=username, role=chosen_role, email=email, mobile=mobile)
        new_user.set_password(password)
        db.session.add(new_user)

        if chosen_role == "staff":
            place = request.form.get("staff_place", "").strip() or "General"
            exp = request.form.get("staff_exp", "0").strip()
            exp_int = 0
            try:
                exp_int = int(exp)
            except:
                pass
            db.session.add(Staff(name=username, phone=mobile, tour_place=place, experience=exp_int, approval_status="Pending", status="Available"))

        db.session.commit()
        flash("Registration successful! Please login.", "success")
        return redirect(url_for("login"))

    return render_template("register.html", role=role)

@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out successfully.", "success")
    return redirect(url_for("landing"))

# ---------------------------------------------------------------- admin --
@app.route("/admin")
@login_required
@role_required("admin")
def admin_dashboard():
    tab = request.args.get("tab", "bookings")
    status_filter = request.args.get("status", "All")
    keyword = request.args.get("q", "").strip()

    ctx = {"tab": tab, "cur_user": current_user(), "status_filter": status_filter, "keyword": keyword}

    if tab == "bookings":
        q = Booking.query
        if status_filter != "All":
            q = q.filter_by(status=status_filter)
        if keyword:
            q = q.filter(Booking.customer_name.like(f"%{keyword}%") | Booking.tour_place.like(f"%{keyword}%"))
        ctx["bookings"] = q.order_by(Booking.id.desc()).all()
        ctx["approved_staff"] = Staff.query.filter_by(approval_status="Approved").all()

    elif tab == "tours":
        ctx["tours"] = Tour.query.order_by(Tour.id.desc()).all()
        ctx["buses"] = Bus.query.order_by(Bus.id.desc()).all()
        ctx["hotel_rooms"] = HotelRoom.query.order_by(HotelRoom.id.desc()).all()

    elif tab == "staff":
        ctx["staff_list"] = Staff.query.order_by(Staff.id.desc()).all()

    elif tab == "hotels":
        ctx["hotel_rooms"] = HotelRoom.query.order_by(HotelRoom.id.desc()).all()

    elif tab == "buses":
        ctx["buses"] = Bus.query.order_by(Bus.id.desc()).all()

    elif tab == "custom":
        ctx["requests"] = CustomRequest.query.order_by(CustomRequest.id.desc()).all()

    elif tab == "reports":
        ctx["total_b"] = Booking.query.count()
        ctx["confirmed"] = Booking.query.filter_by(status="Confirmed").count()
        ctx["cancelled"] = Booking.query.filter_by(status="Cancelled").count()
        ctx["pending"] = Booking.query.filter_by(status="Pending").count()
        ctx["total_t"] = Tour.query.count()

        rev_res = db.session.query(db.func.sum(Booking.total_price)).filter_by(status="Confirmed").scalar()
        ctx["revenue"] = rev_res if rev_res else 0.0

        top_res = db.session.query(Booking.tour_place, db.func.count(Booking.id)).filter_by(status="Confirmed").group_by(Booking.tour_place).order_by(db.func.count(Booking.id).desc()).limit(5).all()
        ctx["top"] = top_res
        ctx["maxc"] = max([x[1] for x in top_res]) if top_res else 1

    elif tab == "users":
        ctx["users"] = User.query.order_by(User.id.desc()).all()

    return render_template("admin_dashboard.html", **ctx)

@app.route("/admin/tour/save", methods=["POST"])
@login_required
@role_required("admin")
def save_tour():
    tour_id = request.form.get("id")
    place = request.form.get("place_name", "").strip()
    dest = request.form.get("destination", "").strip()
    dur = request.form.get("duration", "").strip()
    seats_str = request.form.get("seats", "0")
    sdate = request.form.get("start_date", "")
    edate = request.form.get("end_date", "")
    bus_id_str = request.form.get("bus_id", "").strip()
    hotel_room_id_str = request.form.get("hotel_room_id", "").strip()
    food_str = request.form.get("food", "0")
    food_image = request.form.get("food_image_url", "").strip() or DEFAULT_FOOD_IMAGE
    food_breakfast = request.form.get("food_breakfast", "").strip()
    food_lunch = request.form.get("food_lunch", "").strip()
    food_dinner = request.form.get("food_dinner", "").strip()
    desc = request.form.get("description", "").strip()

    try:
        seats = int(seats_str)
        food = float(food_str or 0)
    except ValueError:
        flash("Invalid numeric values.", "danger")
        return redirect(url_for("admin_dashboard", tab="tours"))

    bus = Bus.query.get(int(bus_id_str)) if bus_id_str else None
    hotel_room = HotelRoom.query.get(int(hotel_room_id_str)) if hotel_room_id_str else None
    price = bus.price_per_seat if bus else 0.0
    hotel = hotel_room.price_per_night if hotel_room else 0.0

    if not place or not dest:
        flash("Tour name and destination are required.", "danger")
    elif not sdate or not edate or sdate > edate:
        flash("Valid start/end dates are required.", "danger")
    elif seats <= 0:
        flash("Seat count is required.", "danger")
    else:
        total = price + food + hotel
        if tour_id:
            t = Tour.query.get_or_404(int(tour_id))
            booked = t.total_seats - t.available_seats
            t.place_name, t.destination, t.duration = place, dest, dur
            t.tour_start_date, t.tour_end_date = sdate, edate
            t.bus_id = bus.id if bus else None
            t.hotel_room_id = hotel_room.id if hotel_room else None
            t.price, t.food_cost, t.hotel_cost, t.total_cost = price, food, hotel, total
            t.food_image_url = food_image
            t.food_breakfast, t.food_lunch, t.food_dinner = food_breakfast, food_lunch, food_dinner
            t.total_seats = seats
            t.available_seats = max(0, seats - booked)
            t.description = desc
            flash(f"'{place}' updated!", "success")
        else:
            db.session.add(Tour(place_name=place, destination=dest, duration=dur,
                                 bus_id=bus.id if bus else None,
                                 hotel_room_id=hotel_room.id if hotel_room else None,
                                 price=price, food_cost=food, hotel_cost=hotel, total_cost=total,
                                 food_image_url=food_image, food_breakfast=food_breakfast,
                                 food_lunch=food_lunch, food_dinner=food_dinner,
                                 total_seats=seats, available_seats=seats,
                                 tour_start_date=sdate, tour_end_date=edate, description=desc))
            flash("New tour added!", "success")
        db.session.commit()
    return redirect(url_for("admin_dashboard", tab="tours"))

@app.route("/admin/tour/<int:tour_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_tour(tour_id):
    t = Tour.query.get_or_404(tour_id)
    db.session.delete(t)
    db.session.commit()
    flash("Tour deleted.", "success")
    return redirect(url_for("admin_dashboard", tab="tours"))

@app.route("/admin/staff/save", methods=["POST"])
@login_required
@role_required("admin")
def save_staff():
    sid = request.form.get("id")
    name = request.form.get("name", "").strip()
    phone = request.form.get("phone", "").strip()
    place = request.form.get("tour_place", "").strip()
    exp_str = request.form.get("experience", "0")
    status = request.form.get("status", "Available")

    if not name or not phone:
        flash("Name and Phone are required.", "danger")
        return redirect(url_for("admin_dashboard", tab="staff"))
    try:
        exp = int(exp_str)
    except:
        exp = 0

    if sid:
        s = Staff.query.get_or_404(int(sid))
        s.name, s.phone, s.tour_place, s.experience, s.status = name, phone, place, exp, status
        flash("Staff updated.", "success")
    else:
        db.session.add(Staff(name=name, phone=phone, tour_place=place, experience=exp, status=status, approval_status="Approved"))
        flash("Staff member added directly.", "success")
    db.session.commit()
    return redirect(url_for("admin_dashboard", tab="staff"))

@app.route("/admin/staff/<int:staff_id>/approve", methods=["POST"])
@login_required
@role_required("admin")
def approve_staff(staff_id):
    s = Staff.query.get_or_404(staff_id)
    s.approval_status = "Approved"
    db.session.commit()
    flash(f"Approved guide {s.name}.", "success")
    return redirect(url_for("admin_dashboard", tab="staff"))

@app.route("/admin/staff/<int:staff_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_staff(staff_id):
    s = Staff.query.get_or_404(staff_id)
    db.session.delete(s)
    db.session.commit()
    flash("Staff record deleted.", "success")
    return redirect(url_for("admin_dashboard", tab="staff"))

@app.route("/admin/hotel/save", methods=["POST"])
@login_required
@role_required("admin")
def save_hotel_room():
    hid = request.form.get("id")
    hotel_name = request.form.get("hotel_name", "").strip()
    location = request.form.get("location", "").strip()
    room_type = request.form.get("room_type", "").strip()
    price_str = request.form.get("price_per_night", "0")
    rooms_str = request.form.get("total_rooms", "0")
    desc = request.form.get("description", "").strip()
    image_url = request.form.get("image_url", "").strip() or None

    if not hotel_name or not location or not room_type:
        flash("Hotel name, location and room type are required.", "danger")
        return redirect(url_for("admin_dashboard", tab="hotels"))
    try:
        price = float(price_str or 0)
        rooms = int(rooms_str or 0)
    except ValueError:
        flash("Invalid numeric values.", "danger")
        return redirect(url_for("admin_dashboard", tab="hotels"))
    if price <= 0 or rooms <= 0:
        flash("Price per night and total rooms must be greater than 0.", "danger")
        return redirect(url_for("admin_dashboard", tab="hotels"))

    if hid:
        h = HotelRoom.query.get_or_404(int(hid))
        booked = h.total_rooms - h.available_rooms
        h.hotel_name, h.location, h.room_type = hotel_name, location, room_type
        h.price_per_night, h.description = price, desc
        h.image_url = image_url
        h.total_rooms = rooms
        h.available_rooms = max(0, rooms - booked)
        flash(f"'{hotel_name}' room updated!", "success")
    else:
        db.session.add(HotelRoom(hotel_name=hotel_name, location=location, room_type=room_type,
                                  price_per_night=price, total_rooms=rooms, available_rooms=rooms,
                                  description=desc, image_url=image_url))
        flash("New hotel room added!", "success")
    db.session.commit()
    return redirect(url_for("admin_dashboard", tab="hotels"))

@app.route("/admin/hotel/<int:hotel_room_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_hotel_room(hotel_room_id):
    h = HotelRoom.query.get_or_404(hotel_room_id)
    db.session.delete(h)
    db.session.commit()
    flash("Hotel room deleted.", "success")
    return redirect(url_for("admin_dashboard", tab="hotels"))

@app.route("/admin/bus/save", methods=["POST"])
@login_required
@role_required("admin")
def save_bus():
    bid = request.form.get("id")
    operator = request.form.get("operator_name", "").strip()
    route = request.form.get("route", "").strip()
    bus_type = request.form.get("bus_type", "AC").strip()
    price_str = request.form.get("price_per_seat", "0")
    seats_str = request.form.get("total_seats", "0")

    if not operator:
        flash("Bus operator name is required.", "danger")
        return redirect(url_for("admin_dashboard", tab="buses"))
    try:
        price = float(price_str or 0)
        seats = int(seats_str or 0)
    except ValueError:
        flash("Invalid numeric values.", "danger")
        return redirect(url_for("admin_dashboard", tab="buses"))
    if price <= 0 or seats <= 0:
        flash("Price per seat and total seats must be greater than 0.", "danger")
        return redirect(url_for("admin_dashboard", tab="buses"))

    if bid:
        b = Bus.query.get_or_404(int(bid))
        booked = b.total_seats - b.available_seats
        b.operator_name, b.route, b.bus_type = operator, route, bus_type
        b.price_per_seat = price
        b.total_seats = seats
        b.available_seats = max(0, seats - booked)
        flash(f"'{operator}' bus updated!", "success")
    else:
        b = Bus(operator_name=operator, route=route, bus_type=bus_type,
                price_per_seat=price, total_seats=seats, available_seats=seats)
        db.session.add(b)
        flash("New bus added!", "success")
    db.session.commit()
    _ensure_bus_seats(b)
    return redirect(url_for("admin_dashboard", tab="buses"))

@app.route("/api/bus/<int:bus_id>/seats")
@login_required
def bus_seats_api(bus_id):
    bus = Bus.query.get_or_404(bus_id)
    _ensure_bus_seats(bus)
    seats = BusSeat.query.filter_by(bus_id=bus.id).order_by(BusSeat.seat_number).all()
    return jsonify({
        "bus_id": bus.id,
        "total_seats": bus.total_seats,
        "seats": [{"number": s.seat_number, "booked": bool(s.is_booked)} for s in seats],
    })

@app.route("/admin/bus/<int:bus_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_bus(bus_id):
    b = Bus.query.get_or_404(bus_id)
    BusSeat.query.filter_by(bus_id=b.id).delete()
    db.session.delete(b)
    db.session.commit()
    flash("Bus deleted.", "success")
    return redirect(url_for("admin_dashboard", tab="buses"))

@app.route("/admin/booking/<int:booking_id>/assign", methods=["POST"])
@login_required
@role_required("admin")
def assign_staff(booking_id):
    b = Booking.query.get_or_404(booking_id)
    sname = request.form.get("staff_name")
    if sname:
        b.assigned_staff = sname
        b.status = "Confirmed"
        db.session.commit()
        flash(f"Assigned {sname} to booking #{b.id}.", "success")
    return redirect(url_for("admin_dashboard", tab="bookings"))

@app.route("/admin/booking/<int:booking_id>/mark_paid", methods=["POST"])
@login_required
@role_required("admin")
def admin_mark_paid(booking_id):
    b = Booking.query.get_or_404(booking_id)
    if b.status == "Cancelled":
        flash("Cannot mark a cancelled booking as paid.", "danger")
    elif b.payment_status == "Paid":
        flash("This booking is already marked as paid.", "warning")
    else:
        b.payment_status = "Paid"
        db.session.commit()
        flash(f"Booking #{b.id} marked as paid.", "success")
    return redirect(url_for("admin_dashboard", tab="bookings"))

@app.route("/admin/booking/<int:booking_id>/cancel", methods=["POST"])
@login_required
@role_required("admin")
def admin_cancel_booking(booking_id):
    b = Booking.query.get_or_404(booking_id)
    if b.status != "Cancelled":
        b.status = "Cancelled"
        t = Tour.query.get(b.tour_id)
        if t:
            t.available_seats += (b.num_people or 1)
        if b.hotel_room_id:
            hr = HotelRoom.query.get(b.hotel_room_id)
            if hr:
                hr.available_rooms += 1
        if b.bus_id:
            bu = Bus.query.get(b.bus_id)
            if bu:
                bu.available_seats += (b.num_people or 1)
            if b.seat_numbers:
                seat_nums = [int(x) for x in b.seat_numbers.split(",") if x.strip()]
                BusSeat.query.filter(BusSeat.bus_id == b.bus_id, BusSeat.seat_number.in_(seat_nums)) \
                    .update({"is_booked": False, "booking_id": None}, synchronize_session=False)
        db.session.commit()
        flash("Booking marked as cancelled.", "success")
    return redirect(url_for("admin_dashboard", tab="bookings"))

@app.route("/admin/booking/<int:booking_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_booking(booking_id):
    b = Booking.query.get_or_404(booking_id)
    if b.status != "Cancelled":
        flash("Only cancelled bookings can be deleted.", "danger")
        return redirect(url_for("admin_dashboard", tab="bookings"))
    db.session.delete(b)
    db.session.commit()
    flash(f"Booking #{booking_id} deleted.", "success")
    return redirect(url_for("admin_dashboard", tab="bookings"))

@app.route("/admin/user/<string:username>/reset", methods=["POST"])
@login_required
@role_required("admin")
def reset_password(username):
    new_pw = request.form.get("new_password", "").strip()
    if not new_pw or len(new_pw) < 6:
        flash("Password must be at least 6 characters.", "danger")
    else:
        u = User.query.filter_by(username=username).first_or_404()
        u.set_password(new_pw)
        db.session.commit()
        flash(f"Password reset for user '{username}'.", "success")
    return redirect(url_for("admin_dashboard", tab="users"))

@app.route("/admin/user/<string:username>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_user(username):
    if username == session.get("username"):
        flash("You cannot delete your own account.", "danger")
        return redirect(url_for("admin_dashboard", tab="users"))
    user = User.query.filter_by(username=username).first_or_404()
    db.session.delete(user)
    db.session.commit()
    flash("User deleted.", "success")
    return redirect(url_for("admin_dashboard", tab="users"))

@app.route("/admin/bookings/export")
@login_required
@role_required("admin")
def export_bookings():
    rows = Booking.query.order_by(Booking.id).all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "Customer", "Phone", "Tour", "Price", "Date", "Status", "Payment", "Staff"])
    for b in rows:
        writer.writerow([b.id, b.customer_name, b.phone, b.tour_place, b.total_price, b.booking_date, b.status, b.payment_status, b.assigned_staff])
    return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename=bookings_export_{date.today()}.csv"})

@app.route("/admin/custom/<int:req_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_custom_request(req_id):
    r = CustomRequest.query.get_or_404(req_id)
    db.session.delete(r)
    db.session.commit()
    flash("Custom request deleted.", "success")
    return redirect(url_for("admin_dashboard", tab="custom"))

@app.route("/admin/custom/<int:req_id>/propose", methods=["POST"])
@login_required
@role_required("admin")
def propose_custom(req_id):
    r = CustomRequest.query.get_or_404(req_id)
    cost = request.form.get("cost", "0")
    sdate = request.form.get("start_date", "")
    edate = request.form.get("end_date", "")

    try:
        f_cost = float(cost)
    except:
        f_cost = 0.0

    if f_cost <= 0 or not sdate or not edate:
        flash("All proposal fields are required.", "danger")
    else:
        r.proposed_price = f_cost
        r.proposed_start_date = sdate
        r.proposed_end_date = edate
        r.status = "Proposed"
        db.session.commit()
        flash("Proposal dispatched to customer lounge.", "success")
    return redirect(url_for("admin_dashboard", tab="custom"))

# ------------------------------------------------------------ customer --
@app.route("/customer")
@login_required
@role_required("customer")
def customer_dashboard():
    tab = request.args.get("tab", "search")
    keyword = request.args.get("q", "").strip()
    sdate = request.args.get("date", "").strip()

    ctx = {"tab": tab, "cur_user": current_user(), "keyword": keyword, "search_date": sdate}

    if tab == "search":
        if sdate:
            ctx["tours"] = Tour.query.filter(Tour.tour_start_date <= sdate, Tour.tour_end_date >= sdate).all()
        else:
            ctx["tours"] = Tour.query.all()
        ctx["hotel_rooms"] = HotelRoom.query.order_by(HotelRoom.hotel_name).all()
        ctx["buses"] = Bus.query.order_by(Bus.operator_name).all()

    elif tab == "all":
        if keyword:
            ctx["tours"] = Tour.query.filter(Tour.place_name.like(f"%{keyword}%") | Tour.destination.like(f"%{keyword}%")).all()
        else:
            ctx["tours"] = Tour.query.all()
        ctx["hotel_rooms"] = HotelRoom.query.order_by(HotelRoom.hotel_name).all()
        ctx["buses"] = Bus.query.order_by(Bus.operator_name).all()

    elif tab == "mine":
        ctx["bookings"] = Booking.query.filter_by(customer_name=session["username"]).order_by(Booking.id.desc()).all()

    elif tab == "custom":
        ctx["requests"] = CustomRequest.query.filter_by(customer_name=session["username"]).order_by(CustomRequest.id.desc()).all()

    return render_template("customer_dashboard.html", **ctx)

@app.route("/customer/book/<int:tour_id>", methods=["POST"])
@login_required
@role_required("customer")
def book_tour(tour_id):
    t = Tour.query.get_or_404(tour_id)
    phone = request.form.get("phone", "").strip()
    people = _safe_int(request.form.get("people", "1"), default=1, minimum=1)
    hotel_room_id = request.form.get("hotel_room_id", "").strip()
    bus_id = request.form.get("bus_id", "").strip()
    seat_numbers_str = request.form.get("seat_numbers", "").strip()

    if not _valid_phone(phone):
        flash("A valid phone number (at least 10 digits) is required.", "danger")
        return redirect(url_for("customer_dashboard", tab="search"))
    if t.available_seats <= 0:
        flash("Sorry, package is completely full.", "danger")
        return redirect(url_for("customer_dashboard", tab="search"))
    if people > t.available_seats:
        flash(f"Only {t.available_seats} seat(s) left for this package.", "danger")
        return redirect(url_for("customer_dashboard", tab="search"))

    total_price = t.total_cost * people
    hotel_room = None
    bus = None

    if hotel_room_id:
        hotel_room = HotelRoom.query.get(int(hotel_room_id))
        if not hotel_room or hotel_room.available_rooms < 1:
            flash("Sorry, the selected hotel room is no longer available.", "danger")
            return redirect(url_for("customer_dashboard", tab="search"))
        if not _locations_match(hotel_room.location, t.destination):
            flash("The selected hotel is not available for this tour's destination.", "danger")
            return redirect(url_for("customer_dashboard", tab="search"))
        total_price += hotel_room.price_per_night

    selected_seats = []
    if bus_id:
        bus = Bus.query.get(int(bus_id))
        if not bus or bus.available_seats < people:
            flash("Sorry, the selected bus doesn't have enough seats left.", "danger")
            return redirect(url_for("customer_dashboard", tab="search"))
        if not _locations_match(bus.route, t.destination):
            flash("The selected bus is not available for this tour's destination.", "danger")
            return redirect(url_for("customer_dashboard", tab="search"))
        total_price += bus.price_per_seat * people

        if not seat_numbers_str:
            flash("Please select your seat(s) on the bus seat map.", "danger")
            return redirect(url_for("customer_dashboard", tab="search"))
        try:
            selected_seats = sorted({int(x) for x in seat_numbers_str.split(",") if x.strip()})
        except ValueError:
            flash("Invalid seat selection.", "danger")
            return redirect(url_for("customer_dashboard", tab="search"))
        if len(selected_seats) != people:
            flash(f"Please select exactly {people} seat(s) on the bus seat map.", "danger")
            return redirect(url_for("customer_dashboard", tab="search"))

        _ensure_bus_seats(bus)
        seat_rows = BusSeat.query.filter(BusSeat.bus_id == bus.id,
                                          BusSeat.seat_number.in_(selected_seats)).all()
        if len(seat_rows) != len(selected_seats) or any(s.is_booked for s in seat_rows):
            flash("Sorry, one or more selected seats were just booked by someone else. Please choose again.", "danger")
            return redirect(url_for("customer_dashboard", tab="search"))

    t.available_seats -= people
    if hotel_room:
        hotel_room.available_rooms -= 1
    if bus:
        bus.available_seats -= people

    booking = Booking(
        customer_name=session["username"], phone=phone, tour_id=t.id, tour_place=t.place_name,
        total_price=total_price, num_people=people, booking_date=date.today().isoformat(),
        status="Pending", assigned_staff="Unassigned", payment_status="Unpaid",
        hotel_room_id=hotel_room.id if hotel_room else None,
        hotel_name=f"{hotel_room.hotel_name} ({hotel_room.room_type})" if hotel_room else None,
        room_type=hotel_room.room_type if hotel_room else None,
        bus_id=bus.id if bus else None,
        bus_operator=bus.operator_name if bus else None,
        bus_type=bus.bus_type if bus else None,
        seat_numbers=",".join(str(n) for n in selected_seats) if selected_seats else None,
    )
    db.session.add(booking)
    db.session.flush()  # get booking.id before we tag the seats

    if bus and selected_seats:
        BusSeat.query.filter(BusSeat.bus_id == bus.id, BusSeat.seat_number.in_(selected_seats)) \
            .update({"is_booked": True, "booking_id": booking.id}, synchronize_session=False)

    db.session.commit()
    flash(f"{people} seat(s) reserved successfully! Complete payment to finalize your schedule.", "success")
    return redirect(url_for("customer_dashboard", tab="mine"))

@app.route("/customer/booking/<int:booking_id>/cancel", methods=["POST"])
@login_required
@role_required("customer")
def cancel_booking(booking_id):
    b = Booking.query.filter_by(id=booking_id, customer_name=session["username"]).first_or_404()
    if b.status == "Pending":
        b.status = "Cancelled"
        t = Tour.query.get(b.tour_id)
        if t:
            t.available_seats += (b.num_people or 1)
        if b.hotel_room_id:
            hr = HotelRoom.query.get(b.hotel_room_id)
            if hr:
                hr.available_rooms += 1
        if b.bus_id:
            bu = Bus.query.get(b.bus_id)
            if bu:
                bu.available_seats += (b.num_people or 1)
            if b.seat_numbers:
                seat_nums = [int(x) for x in b.seat_numbers.split(",") if x.strip()]
                BusSeat.query.filter(BusSeat.bus_id == b.bus_id, BusSeat.seat_number.in_(seat_nums)) \
                    .update({"is_booked": False, "booking_id": None}, synchronize_session=False)
        db.session.commit()
        flash("Booking cancelled successfully.", "success")
    return redirect(url_for("customer_dashboard", tab="mine"))

def _sslcz_callback_urls():
    base = APP_BASE_URL.rstrip("/")
    return {
        "success": f"{base}/payment/success",
        "fail": f"{base}/payment/fail",
        "cancel": f"{base}/payment/cancel",
        "ipn": f"{base}/payment/ipn",
    }

def _sslcz_validate(val_id):
    """Server-to-server validation of a completed SSLCommerz transaction."""
    params = {
        "val_id": val_id,
        "store_id": SSLCZ_STORE_ID,
        "store_passwd": SSLCZ_STORE_PASSWORD,
        "format": "json",
    }
    try:
        resp = requests.get(SSLCZ_VALIDATION_URL, params=params, timeout=15)
        return resp.json()
    except Exception:
        return {}

@app.route("/customer/booking/<int:booking_id>/pay", methods=["POST"])
@login_required
@role_required("customer")
def initiate_payment(booking_id):
    b = Booking.query.filter_by(id=booking_id, customer_name=session["username"]).first_or_404()
    if b.status != "Confirmed":
        flash("This booking isn't confirmed yet, so it can't be paid for.", "danger")
        return redirect(url_for("customer_dashboard", tab="mine"))
    if b.payment_status == "Paid":
        flash("This booking is already paid.", "warning")
        return redirect(url_for("customer_dashboard", tab="mine"))

    u = User.query.filter_by(username=session["username"]).first()
    tran_id = f"TRIPNEST-{b.id}-{secrets.token_hex(4)}"
    b.tran_id = tran_id
    db.session.commit()

    # Customer's chosen payment channel from the "Pay Now" dropdown, e.g.
    # "internetbank" (all bank net-banking), "mobilebank" (bKash/Nagad/Rocket),
    # or a card group like "mastercard,visacard,amexcard". Only allow known,
    # safe values through — anything unexpected falls back to "" (SSLCommerz's
    # own full method-selection page), so a bad/unknown value can't break the
    # gateway call.
    ALLOWED_PAYMENT_CHANNELS = {
        "", "internetbank", "mobilebank", "mastercard,visacard,amexcard",
    }
    payment_channel = request.form.get("payment_channel", "").strip()
    if payment_channel not in ALLOWED_PAYMENT_CHANNELS:
        payment_channel = ""

    urls = _sslcz_callback_urls()
    payload = {
        "store_id": SSLCZ_STORE_ID,
        "store_passwd": SSLCZ_STORE_PASSWORD,
        "total_amount": f"{b.total_price:.2f}",
        "currency": "BDT",
        "tran_id": tran_id,
        "success_url": urls["success"],
        "fail_url": urls["fail"],
        "cancel_url": urls["cancel"],
        "ipn_url": urls["ipn"],
        "cus_name": b.customer_name,
        "cus_email": (u.email if u and u.email else "customer@tripnest.example"),
        "cus_add1": "Dhaka",
        "cus_city": "Dhaka",
        "cus_country": "Bangladesh",
        "cus_phone": b.phone or "01700000000",
        "shipping_method": "NO",
        "product_name": b.tour_place or "Tour Package",
        "product_category": "Travel",
        "product_profile": "general",
        "num_of_item": 1,
        "value_a": str(b.id),
    }
    if payment_channel:
        # Restricts/customizes which gateway list SSLCommerz shows first
        # (its own "gateway list customization" feature) instead of the
        # generic all-methods selection screen.
        payload["multi_card_name"] = payment_channel

    try:
        resp = requests.post(SSLCZ_API_URL, data=payload, timeout=15)
        result = resp.json()
    except Exception as e:
        flash(f"Could not reach the payment gateway: {e}", "danger")
        return redirect(url_for("customer_dashboard", tab="mine"))

    if result.get("status") == "SUCCESS" and result.get("GatewayPageURL"):
        return redirect(result["GatewayPageURL"])

    flash(f"Payment initiation failed: {result.get('failedreason', 'Unknown error from the payment gateway.')}", "danger")
    return redirect(url_for("customer_dashboard", tab="mine"))

@app.route("/payment/success", methods=["POST", "GET"])
def payment_success():
    tran_id = request.values.get("tran_id")
    val_id = request.values.get("val_id")
    b = Booking.query.filter_by(tran_id=tran_id).first() if tran_id else None
    if not b:
        flash("Payment reference not found.", "danger")
        return redirect(url_for("landing"))

    result = _sslcz_validate(val_id) if val_id else {}
    if result.get("status") in ("VALID", "VALIDATED"):
        b.payment_status = "Paid"
        b.payment_method = result.get("card_type") or request.values.get("card_type") or "Online"
        db.session.commit()
        flash(f"Payment successful for booking #{b.id}! Thank you.", "success")
    else:
        flash("We could not verify this payment with SSLCommerz. If money was deducted, please contact support.", "danger")
    return redirect(url_for("login"))

@app.route("/payment/fail", methods=["POST", "GET"])
def payment_fail():
    flash("Payment failed. Please try again.", "danger")
    return redirect(url_for("login"))

@app.route("/payment/cancel", methods=["POST", "GET"])
def payment_cancel():
    flash("Payment was cancelled.", "warning")
    return redirect(url_for("login"))

@app.route("/payment/ipn", methods=["POST"])
def payment_ipn():
    """Server-to-server notification from SSLCommerz; keeps payment status
    correct even if the customer closes the browser before the redirect."""
    tran_id = request.values.get("tran_id")
    val_id = request.values.get("val_id")
    b = Booking.query.filter_by(tran_id=tran_id).first() if tran_id else None
    if b and val_id:
        result = _sslcz_validate(val_id)
        if result.get("status") in ("VALID", "VALIDATED") and b.payment_status != "Paid":
            b.payment_status = "Paid"
            b.payment_method = result.get("card_type") or "Online"
            db.session.commit()
    return ("OK", 200)

@app.route("/customer/booking/<int:booking_id>/review", methods=["POST"])
@login_required
@role_required("customer")
def submit_review(booking_id):
    b = Booking.query.filter_by(id=booking_id, customer_name=session["username"]).first_or_404()
    rating = request.form.get("rating", "5")
    comment = request.form.get("comment", "").strip()
    db.session.add(Review(tour_id=b.tour_id, tour_place=b.tour_place, customer_name=session["username"], rating=int(rating), comment=comment))
    db.session.commit()
    flash("Thank you for your review!", "success")
    return redirect(url_for("customer_dashboard", tab="mine"))

@app.route("/customer/custom/submit", methods=["POST"])
@login_required
@role_required("customer")
def submit_custom():
    dest = request.form.get("destination", "").strip()
    people = request.form.get("people", "1")
    phone = request.form.get("phone", "").strip()
    notes = request.form.get("notes", "").strip()

    if not dest or not _valid_phone(phone):
        flash("Destination and a valid phone number (at least 10 digits) are required.", "danger")
    else:
        db.session.add(CustomRequest(customer_name=session["username"], phone=phone, destination=dest, num_people=int(people), notes=notes, status="Pending"))
        db.session.commit()
        flash("Request sent!", "success")
    return redirect(url_for("customer_dashboard", tab="custom"))

@app.route("/customer/custom/<int:req_id>/accept", methods=["POST"])
@login_required
@role_required("customer")
def accept_proposal(req_id):
    r = CustomRequest.query.get_or_404(req_id)
    if r.status != "Proposed":
        flash("Nothing to accept.", "warning")
        return redirect(url_for("customer_dashboard", tab="custom"))

    tour = Tour(place_name=f"Custom: {r.destination}", destination=r.destination, duration="Custom", price=r.proposed_price, food_cost=0, hotel_cost=0, total_cost=r.proposed_price, total_seats=r.num_people, available_seats=0, tour_start_date=r.proposed_start_date, tour_end_date=r.proposed_end_date, description="Custom Tour Request")
    db.session.add(tour)
    db.session.flush()

    db.session.add(Booking(customer_name=session["username"], phone=r.phone, tour_id=tour.id, tour_place=tour.place_name, total_price=r.proposed_price, num_people=r.num_people, booking_date=date.today().isoformat(), status="Pending", assigned_staff="Unassigned", payment_status="Unpaid"))
    r.status = "Accepted"
    db.session.commit()
    flash("Custom tour booked! Admin will assign staff soon.", "success")
    return redirect(url_for("customer_dashboard", tab="custom"))

# ---------------------------------------------------------------- staff --
@app.route("/staff")
@login_required
@role_required("staff")
def staff_dashboard():
    tab = request.args.get("tab", "assigned")
    profile = Staff.query.filter_by(name=session["username"]).first()
    approval = profile.approval_status if profile else "Pending"
    ctx = {"tab": tab, "approval": approval, "cur_user": current_user()}

    if approval == "Approved":
        if tab == "assigned":
            ctx["bookings"] = Booking.query.filter_by(assigned_staff=session["username"], status="Confirmed").order_by(Booking.id.desc()).all()
        elif tab == "stats":
            ctx["total_assigned"] = Booking.query.filter_by(assigned_staff=session["username"], status="Confirmed").count()
            ctx["paid_assigned"] = Booking.query.filter_by(assigned_staff=session["username"], status="Confirmed", payment_status="Paid").count()
    return render_template("staff_dashboard.html", **ctx)

# --------------------------------------------------------------- profile --
@app.route("/profile/save", methods=["POST"])
@login_required
def save_profile():
    user = current_user()
    user.email = request.form.get("email", "").strip()
    user.mobile = request.form.get("mobile", "").strip()
    new_pw = request.form.get("password", "").strip()
    if new_pw:
        if len(new_pw) < 6:
            flash("Password must be at least 6 characters.", "danger")
            return redirect(url_for(session["role"] + "_dashboard", tab="profile"))
        user.set_password(new_pw)
    db.session.commit()
    flash("Profile updated successfully!", "success")
    return redirect(url_for(session["role"] + "_dashboard", tab="profile"))

# ----------------------------------------------------------------- style --
@app.route("/style.css")
def style_css():
    css = """
    :root {
      --bg-dark: #f8fafc;
      --panel-dark: #ffffff;
      --border-dark: #e2e8f0;
      --text-main: #0f172a;
      --sand-dim: #64748b;
      --teal: #059669;
      --coral: #f59e0b;
      --coral-hover: #b45309;
    }
    body {
      background: var(--bg-dark);
      color: var(--text-main);
      font-family: 'Inter', sans-serif;
      margin: 0; padding: 0;
    }
    .landing-wrap, .auth-wrap {
      display: flex; justify-content: center; align-items: center; min-height: 100vh;
    }
    .landing-card, .auth-box {
      background: var(--panel-dark);
      border: 1px solid var(--border-dark);
      border-radius: 12px; padding: 32px; width: 100%; max-width: 420px;
      box-shadow: 0 4px 16px rgba(15,23,42,0.06);
    }

    /* ---------- Subtle-lift hero page ---------- */
    .hero-3d-wrap {
      position: relative; min-height: 100vh; display: flex; justify-content: center; align-items: center;
      overflow: hidden; padding: 24px;
      background-color: #f8fafc;
      background-image:
        radial-gradient(circle at 12% 12%, rgba(5,150,105,0.14), transparent 42%),
        radial-gradient(circle at 88% 88%, rgba(245,158,11,0.12), transparent 42%),
        linear-gradient(135deg, transparent 47.5%, rgba(5,150,105,0.07) 49%, rgba(245,158,11,0.07) 51%, transparent 52.5%),
        radial-gradient(rgba(15,23,42,0.09) 1.4px, transparent 1.4px);
      background-size: auto, auto, auto, 26px 26px;
      background-position: 0 0, 0 0, 0 0, 0 0;
    }
    .hero-orb {
      position: absolute; border-radius: 50%; filter: blur(70px); opacity: 0.4;
      animation: orb-float 9s ease-in-out infinite; pointer-events: none;
    }
    .hero-orb-1 { width: 280px; height: 280px; background: #059669; top: -4%; right: 10%; left: auto; }
    .hero-orb-2 { width: 320px; height: 320px; background: #f59e0b; bottom: -6%; left: 8%; right: auto; animation-delay: -4s; }
    @keyframes orb-float {
      0%, 100% { transform: translate(0, 0); }
      50% { transform: translate(18px, -22px); }
    }
    .hero-float {
      position: absolute; font-size: 34px; opacity: 0.3; animation: hero-drift 7s ease-in-out infinite;
      filter: drop-shadow(0 6px 10px rgba(15,23,42,0.12)); pointer-events: none;
    }
    .hero-float-1 { top: 12%; right: 16%; animation-delay: 0s; }
    .hero-float-2 { bottom: 16%; left: 9%; animation-delay: -2.3s; }
    .hero-float-3 { top: 50%; right: 5%; animation-delay: -4.6s; }
    .hero-float-4 { top: 20%; left: 6%; animation-delay: -1.2s; }
    @keyframes hero-drift {
      0%, 100% { transform: translateY(0) rotate(0deg); }
      50% { transform: translateY(-18px) rotate(6deg); }
    }
    .subtle-card {
      position: relative; z-index: 2;
      background: #ffffff;
      border: 1px solid var(--border-dark);
      box-shadow: 0 4px 16px rgba(15,23,42,0.06);
      transition: transform 0.2s ease, box-shadow 0.2s ease;
    }
    .subtle-card:hover {
      transform: translateY(-5px);
      box-shadow: 0 20px 40px rgba(15,23,42,0.12), 0 6px 12px rgba(15,23,42,0.08);
    }
    .hero-stats { display: flex; gap: 10px; margin: 18px 0; }
    .hero-stat {
      flex: 1; text-align: center; background: rgba(5,150,105,0.06);
      border: 1px solid var(--border-dark); border-radius: 8px; padding: 10px 6px;
      transition: transform 0.2s ease;
      opacity: 0; transform: translateY(-26px);
      animation: stat-drop 0.55s cubic-bezier(0.34,1.56,0.64,1) forwards;
    }
    .hero-stat:nth-child(1) { animation-delay: 0.15s; }
    .hero-stat:nth-child(2) { animation-delay: 0.32s; }
    .hero-stat:nth-child(3) { animation-delay: 0.49s; }
    @keyframes stat-drop {
      0% { opacity: 0; transform: translateY(-26px); }
      100% { opacity: 1; transform: translateY(0); }
    }
    .hero-stat:hover { transform: translateY(-3px); }
    .hero-stat-num { font-size: 18px; font-weight: 700; color: var(--teal); }
    .hero-stat-lbl { font-size: 10px; color: var(--sand-dim); margin-top: 2px; }
    @media (max-width: 600px) {
      .hero-float { display: none; }
      .hero-stats { flex-direction: column; }
    }

    /* ---------- Splash / loading screen ---------- */
    .splash-screen {
      position: fixed; inset: 0; z-index: 9999;
      display: flex; flex-direction: column; align-items: center; justify-content: center;
      background: linear-gradient(135deg, #064e3b 0%, #059669 45%, #34d399 100%);
      transition: opacity 0.6s ease, visibility 0.6s ease;
      opacity: 1; visibility: visible;
    }
    .splash-screen.hide { opacity: 0; visibility: hidden; pointer-events: none; }
    .splash-icon {
      width: 84px; height: 84px; border-radius: 22px;
      background: rgba(255,255,255,0.16);
      border: 1px solid rgba(255,255,255,0.25);
      display: flex; align-items: center; justify-content: center;
      font-size: 40px; margin-bottom: 20px;
      box-shadow: 0 10px 30px rgba(2,8,23,0.25), inset 0 1px 0 rgba(255,255,255,0.3);
    }
    .splash-title { font-size: 28px; font-weight: 800; color: #ffffff; letter-spacing: 0.5px; }
    .splash-sub {
      font-size: 11px; font-weight: 600; letter-spacing: 2px; text-transform: uppercase;
      color: rgba(255,255,255,0.85); margin-top: 6px;
    }
    .splash-progress-track {
      width: 220px; height: 4px; border-radius: 4px; margin-top: 24px;
      background: rgba(255,255,255,0.25); overflow: hidden;
    }
    .splash-progress-bar {
      height: 100%; width: 0%; border-radius: 4px;
      background: linear-gradient(90deg, #34d399, #f59e0b);
      animation: splash-fill 1.4s ease forwards;
    }
    @keyframes splash-fill {
      0% { width: 0%; }
      100% { width: 100%; }
    }
    .splash-loading-text { margin-top: 14px; font-size: 13px; color: rgba(255,255,255,0.8); }
    .logo-mark { color: var(--teal); font-size: 12px; text-transform: uppercase; letter-spacing: 2px; font-weight: 600; margin-bottom: 8px; }
    h1, h2, h3 { margin-top: 0; color: var(--text-main); }
    .tagline { color: var(--sand-dim); margin-bottom: 24px; font-size: 15px; }
    .divider { height: 1px; background: var(--border-dark); margin: 20px 0; }
    .stack { display: flex; flex-direction: column; gap: 12px; }
    .btn {
      padding: 10px 16px; border-radius: 6px; font-weight: 500; text-align: center;
      text-decoration: none; cursor: pointer; border: none; font-size: 14px;
      display: inline-flex; align-items: center; justify-content: center;
      position: relative; box-shadow: 0 3px 0 rgba(0,0,0,0.18), 0 4px 8px rgba(15,23,42,0.15);
      transition: transform 0.12s ease, box-shadow 0.12s ease;
    }
    .btn:hover { transform: translateY(-2px); box-shadow: 0 5px 0 rgba(0,0,0,0.18), 0 8px 14px rgba(15,23,42,0.18); }
    .btn:active { transform: translateY(1px); box-shadow: 0 1px 0 rgba(0,0,0,0.18), 0 2px 4px rgba(15,23,42,0.15); }
    .btn-coral { background: var(--coral); color: #fff; }
    .btn-coral:hover { background: var(--coral-hover); }
    .btn-outline-coral { border: 1px solid var(--coral); color: var(--coral); background: transparent; }
    .btn-teal { background: #047857; color: #fff; }
    .btn-success { background: #16a34a; color: #fff; }
    .btn-danger { background: #dc2626; color: #fff; }
    .btn-warning { background: #ea580c; color: #fff; }
    .btn-outline { border: 1px solid var(--border-dark); color: var(--text-main); background: #ffffff; }
    .btn-ghost { background: transparent; color: var(--sand-dim); }
    .btn-sm { padding: 4px 8px; font-size: 12px; border-radius: 4px; }
    .btn:disabled { opacity: 0.4; cursor: not-allowed; }
    .notice { margin-top: 20px; font-size: 12px; background: rgba(245,158,11,0.08); border: 1px dashed var(--coral); padding: 12px; border-radius: 6px; color: #92400e; text-align:center;}
    .notice.muted { border-color: var(--border-dark); background: transparent; color: var(--sand-dim); }
    .mono { font-family: 'JetBrains Mono', monospace; }
    .auth-box h2 { margin-bottom: 4px; }
    .modal-sub { color: var(--sand-dim); font-size: 14px; }
    .field { display: flex; flex-direction: column; gap: 6px; margin-bottom: 16px; }
    .field label { font-size: 13px; color: var(--sand-dim); font-weight: 500; }
    .field input, .field select, .field textarea, .search-input {
      background: #ffffff; border: 1px solid var(--border-dark); color: var(--text-main);
      padding: 8px 12px; border-radius: 6px; font-family: inherit; font-size: 14px;
    }
    .field input:focus, .search-input:focus { border-color: var(--teal); outline: none; }
    .field input:-webkit-autofill,
    .field input:-webkit-autofill:hover,
    .field input:-webkit-autofill:focus,
    .field input:-webkit-autofill:active,
    .search-input:-webkit-autofill {
      -webkit-text-fill-color: var(--text-main) !important;
      -webkit-box-shadow: 0 0 0 1000px #ffffff inset !important;
      box-shadow: 0 0 0 1000px #ffffff inset !important;
      caret-color: var(--text-main);
      transition: background-color 9999s ease-in-out 0s;
    }
    .field input:autofill { background: #ffffff !important; }
    .role-row { display: flex; gap: 8px; margin-bottom: 20px; }
    .role-pill {
      flex: 1; text-align: center; padding: 8px; border-radius: 6px;
      border: 1px solid var(--border-dark); color: var(--sand-dim); text-decoration: none; font-size: 13px;
    }
    .role-pill.active { border-color: var(--teal); color: var(--teal); background: rgba(5,150,105,0.08); }
    
    .dashboard-container { display: flex; min-height: 100vh; }
    .sidebar { width: 260px; background: #ffffff; border-right: 1px solid var(--border-dark); display:flex; flex-direction:column; }
    .sidebar-brand { padding: 20px; border-bottom: 1px solid var(--border-dark); display: flex; align-items: center; gap: 12px; }
    .avatar-tn { width: 36px; height: 36px; background: linear-gradient(145deg, #34d399, var(--teal)); border-radius: 8px; display:flex; align-items:center; justify-content:center; font-weight:700; color:#fff; box-shadow: 0 3px 0 #065f46, 0 6px 12px rgba(5,150,105,0.35), inset 0 1px 0 rgba(255,255,255,0.4); }
    .brand-name { font-weight: 600; font-size: 16px; color: var(--text-main); }
    .brand-sub { font-size: 11px; color: var(--sand-dim); }
    .tabs-vertical { padding: 16px 8px; display: flex; flex-direction: column; gap: 4px; flex: 1; }
    .tab-link {
      display: flex; align-items: center; padding: 10px 12px; color: var(--sand-dim);
      text-decoration: none; border-radius: 6px; font-size: 14px; font-weight: 500; gap: 8px;
    }
    .tab-link:hover { background: #f1f5f9; color: var(--text-main); }
    .tab-link.active { background: var(--teal); color: #fff; }
    .sidebar-footer { padding: 12px 20px; border-top: 1px solid var(--border-dark); }
    .connected-db { font-size: 11px; color: #16a34a; font-family: monospace; }
    
    .main-content { flex: 1; display: flex; flex-direction: column; background: #f8fafc; }
    .topbar { padding: 20px 32px; border-bottom: 1px solid var(--border-dark); display: flex; justify-content: space-between; align-items: center; background: #ffffff; }
    .tour-ops-tag { font-size: 10px; font-weight: 700; color: var(--teal); letter-spacing: 1.5px; }
    .main-title { font-size: 22px; font-weight: 700; color: var(--text-main); margin: 2px 0; }
    .main-subtitle { font-size: 13px; color: var(--sand-dim); }
    .live-data-tag { font-size: 11px; background: rgba(16,163,74,0.08); border: 1px solid #16a34a; color: #16a34a; padding: 4px 8px; border-radius: 20px; font-family:monospace; display: inline-flex; align-items: center; gap: 6px; }
    .live-dot { width: 7px; height: 7px; border-radius: 50%; background: #16a34a; box-shadow: 0 0 0 rgba(22,163,74,0.5); animation: live-pulse 1.6s infinite; }
    @keyframes live-pulse {
      0% { box-shadow: 0 0 0 0 rgba(22,163,74,0.5); }
      70% { box-shadow: 0 0 0 6px rgba(22,163,74,0); }
      100% { box-shadow: 0 0 0 0 rgba(22,163,74,0); }
    }
    
    .content { padding: 32px; display: flex; flex-direction: column; gap: 24px; perspective: 1200px; }
    .banner-3d {
      background-color: #1e293b; background-size: cover; background-position: center; background-repeat: no-repeat;
      border: 1px solid var(--border-dark); border-radius: 12px; padding: 24px;
      box-shadow: 0 20px 40px -12px rgba(15,23,42,0.35), 0 8px 16px rgba(15,23,42,0.15);
      position: relative; overflow: hidden; min-height: 220px; display: flex; align-items: flex-end;
      transform: rotateX(2deg) rotateY(-1deg);
      transform-style: preserve-3d; transition: transform 0.3s ease, box-shadow 0.3s ease;
    }
    .banner-3d:hover {
      transform: rotateX(0deg) rotateY(0deg) translateY(-4px);
      box-shadow: 0 28px 50px -12px rgba(15,23,42,0.4), 0 10px 20px rgba(15,23,42,0.2);
    }
    .banner-3d-overlay {
      position: absolute; inset: 0; pointer-events: none;
      background: linear-gradient(180deg, rgba(15,23,42,0.05) 0%, rgba(15,23,42,0.35) 55%, rgba(15,23,42,0.85) 100%);
    }
    .banner-3d-inner { position: relative; z-index: 1; }
    .banner-3d::before {
      content: ''; position: absolute; inset: 0; border-radius: 12px; pointer-events: none;
      background: linear-gradient(160deg, rgba(255,255,255,0.12) 0%, rgba(255,255,255,0) 35%);
    }
    .banner-3d::after {
      content: ''; position: absolute; top: -50%; right: -20%; width: 300px; height: 300px;
      background: radial-gradient(circle, rgba(5,150,105,0.2) 0%, transparent 70%); transform: rotate(-45deg);
    }
    .banner-tag { font-size: 10px; font-weight: 600; color: #cbd5e1; letter-spacing: 1px; }
    .banner-3d h2 { margin: 6px 0; font-size: 20px; color: #fff; }
    .banner-3d p { margin: 0; color: #cbd5e1; font-size: 13px; }
    
    .panel { background: #ffffff; border: 1px solid var(--border-dark); border-radius: 8px; padding: 20px; box-shadow: 0 1px 3px rgba(15,23,42,0.04), 0 6px 16px rgba(15,23,42,0.04); transition: transform 0.2s ease, box-shadow 0.2s ease; }
    .tn-modal-overlay { display: none; position: fixed; inset: 0; background: rgba(15,23,42,0.55); z-index: 60; align-items: center; justify-content: center; padding: 20px; }
    .tn-modal-box { max-width: 480px; width: 100%; max-height: 90vh; overflow-y: auto; }
    .tn-price-line { display: flex; justify-content: space-between; font-size: 13px; padding: 4px 0; color: var(--sand-dim); }
    .tn-price-total { display: flex; justify-content: space-between; font-weight: 700; font-size: 16px; padding-top: 8px; margin-top: 6px; border-top: 1px dashed var(--border-dark); }
    .panel:hover { transform: translateY(-3px); box-shadow: 0 4px 8px rgba(15,23,42,0.06), 0 14px 28px rgba(15,23,42,0.09); }
    .panel-title { font-size: 16px; font-weight: 600; color: var(--text-main); margin-bottom: 16px; display:flex; align-items:center; gap:8px; }
    .row { display: flex; align-items: center; gap: 8px; }
    .grow { flex: 1; }
    .empty-state { text-align: center; padding: 32px; color: var(--sand-dim); font-size: 14px; border: 1px dashed var(--border-dark); border-radius: 6px; }
    
    table.data { width: 100%; border-collapse: collapse; text-align: left; font-size: 14px; }
    table.data th { padding: 12px; border-bottom: 2px solid var(--border-dark); color: var(--sand-dim); font-weight: 500; font-size: 13px; }
    table.data td { padding: 12px; border-bottom: 1px solid var(--border-dark); color: var(--text-main); }
    table.data tr:hover td { background: #f8fafc; }
    
    .tag { font-size: 11px; padding: 2px 6px; border-radius: 4px; font-weight: 600; text-transform: uppercase; font-family: monospace; }
    .tag.pending { background: rgba(234,88,12,0.1); color: #c2410c; border: 1px solid #ea580c; }
    .tag.confirmed, .tag.ok, .tag.paid { background: rgba(22,163,74,0.1); color: #15803d; border: 1px solid #16a34a; }
    .tag.cancelled, .tag.full, .tag.unpaid { background: rgba(220,38,38,0.1); color: #b91c1c; border: 1px solid #dc2626; }
    .tag.proposed, .tag.low { background: rgba(202,138,4,0.1); color: #a16207; border: 1px solid #ca8a04; }
    .tag.available { background: rgba(5,150,105,0.1); color: #065f46; border: 1px solid #059669; }
    
    .stat-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 12px; }
    .stat-card { background: #ffffff; padding: 16px; border-radius: 8px; border: 1px solid var(--border-dark); border-top: 4px solid var(--border-dark); box-shadow: 0 1px 3px rgba(15,23,42,0.04), 0 6px 14px rgba(15,23,42,0.05); transition: transform 0.2s ease, box-shadow 0.2s ease; }
    .stat-card:hover { transform: translateY(-4px) scale(1.02); box-shadow: 0 4px 8px rgba(15,23,42,0.06), 0 16px 28px rgba(15,23,42,0.1); }
    .stat-card .num { font-size: 20px; font-weight: 700; color: var(--text-main); }
    .stat-card .lbl { font-size: 12px; color: var(--sand-dim); margin-top: 4px; }
    .border-teal { border-top-color: var(--teal); }
    .border-success { border-top-color: #16a34a; }
    .border-danger { border-top-color: #dc2626; }
    .border-warning { border-top-color: #ea580c; }
    
    .bars { display: flex; align-items: flex-end; gap: 20px; height: 160px; padding-top: 20px; margin-top: 16px; border-bottom: 1px solid var(--border-dark); }
    .bar-col { flex: 1; display: flex; flex-direction: column; align-items: center; gap: 8px; height: 100%; justify-content: flex-end; }
    .bar { width: 100%; max-width: 40px; background: linear-gradient(to top, #047857, #34d399); border-radius: 4px 4px 0 0; min-height: 4px; transition: height 0.3s ease, transform 0.2s ease; box-shadow: 2px 0 4px rgba(4,120,87,0.25), inset -2px 0 4px rgba(0,0,0,0.15), inset 2px 0 4px rgba(255,255,255,0.25); }
    .bar:hover { transform: scaleX(1.08); }

    .tn-seatmap-wrap { border: 1px solid var(--border-dark); border-radius: 10px; padding: 12px; background: #f8fafc; }
    .tn-seatmap-header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; font-size: 12px; font-weight: 600; color: var(--text-main); margin-bottom: 10px; }
    .tn-seatmap-legend { display: flex; align-items: center; gap: 6px; font-weight: 500; color: var(--sand-dim); }
    .tn-legend-dot { display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 2px; vertical-align: middle; }
    .tn-legend-green { background: #22c55e; }
    .tn-legend-red { background: #ef4444; }
    .tn-legend-blue { background: #2563eb; }
    .tn-bus-shape { border: 2px solid var(--border-dark); border-radius: 16px 16px 6px 6px; padding: 12px; background: #ffffff; }
    .tn-driver-row { font-size: 11px; color: var(--sand-dim); text-align: right; margin-bottom: 8px; padding-right: 4px; }
    .tn-seatmap-grid { display: grid; grid-template-columns: repeat(5, 1fr); gap: 8px; }
    .tn-seat { aspect-ratio: 1 / 1; border-radius: 8px 8px 4px 4px; border: none; font-size: 12px; font-weight: 700; cursor: pointer; display: flex; align-items: center; justify-content: center; transition: transform 0.12s ease, box-shadow 0.12s ease; color: #ffffff; }
    .tn-seat-available { background: #22c55e; box-shadow: inset 0 -3px 0 rgba(0,0,0,0.15); }
    .tn-seat-available:hover { transform: translateY(-2px); box-shadow: 0 3px 6px rgba(34,197,94,0.4); }
    .tn-seat-booked { background: #ef4444; cursor: not-allowed; opacity: 0.85; box-shadow: inset 0 -3px 0 rgba(0,0,0,0.15); }
    .tn-seat-selected { background: #2563eb !important; box-shadow: 0 0 0 2px #2563eb, inset 0 -3px 0 rgba(0,0,0,0.2) !important; transform: translateY(-2px); }
    .tn-seat-aisle { grid-column: span 1; }
    .bar-val { font-size: 11px; font-family: monospace; color: var(--text-main); }
    .bar-lbl { font-size: 11px; color: var(--sand-dim); text-align: center; text-overflow: ellipsis; overflow: hidden; white-space: nowrap; width: 100%; }
    
    .flash-wrap { position: fixed; bottom: 20px; right: 20px; display: flex; flex-direction: column; gap: 8px; z-index: 9999; }
    .toast { background: #ffffff; border: 1px solid var(--border-dark); color: var(--text-main); padding: 12px 20px; border-radius: 6px; font-size: 14px; box-shadow: 0 10px 15px -3px rgba(15,23,42,0.15); border-left: 4px solid var(--teal); }
    .toast.success { border-left-color: #16a34a; }
    .toast.danger { border-left-color: #dc2626; }
    .toast.warning { border-left-color: #ea580c; }
    
    @media(max-width: 768px) {
      .dashboard-container { flex-direction: column; }
      .sidebar { width: 100%; border-right: none; border-bottom: 1px solid var(--border-dark); }
      .tabs-vertical { flex-direction: row; flex-wrap: wrap; }
      .topbar { flex-direction: column; align-items: flex-start; gap: 12px; }
    }
    """
    resp = Response(css, mimetype="text/css")
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp

# ==================================================================== RUN
def _ensure_schema():
    """Lightweight migration so an existing DB automatically picks up any newer
    columns added to the models over time (SQLite can't do this via create_all(),
    which only creates brand-new tables and never alters existing ones).

    It also heals tables that carry a *legacy* NOT NULL column which is no
    longer part of the current model (for example an old ``buses.name``
    column from an earlier version of the schema). Left in place, such a
    column blocks every new INSERT with an IntegrityError, since the app
    never supplies a value for a field it doesn't know about anymore.
    SQLite can't just relax/drop that constraint with ALTER TABLE, so the
    table is rebuilt: renamed aside, recreated from the current model, any
    data in columns that still exist is copied over, and the old copy is
    dropped."""
    from sqlalchemy import text

    def rebuild_if_legacy_notnull(model):
        table_name = model.__tablename__
        model_cols = [c.name for c in model.__table__.columns]

        info = list(db.session.execute(text(f"PRAGMA table_info({table_name})")))
        existing_cols = [row[1] for row in info]
        notnull_flag = {row[1]: row[3] for row in info}  # column name -> notnull (0/1)

        legacy_notnull = [c for c in existing_cols if c not in model_cols and notnull_flag.get(c)]
        if not legacy_notnull:
            return  # nothing stale to fix

        tmp_name = f"_{table_name}_legacy"
        db.session.execute(text(f"ALTER TABLE {table_name} RENAME TO {tmp_name}"))
        db.session.commit()

        model.__table__.create(db.engine)

        common_cols = [c for c in model_cols if c in existing_cols]
        cols_sql = ", ".join(f'"{c}"' for c in common_cols)
        db.session.execute(text(f"INSERT INTO {table_name} ({cols_sql}) SELECT {cols_sql} FROM {tmp_name}"))
        db.session.execute(text(f"DROP TABLE {tmp_name}"))
        db.session.commit()

    def sync_table(model):
        table_name = model.__tablename__
        existing = {row[1] for row in db.session.execute(text(f"PRAGMA table_info({table_name})"))}
        if not existing:
            return  # table doesn't exist yet — db.create_all() already handles that case

        rebuild_if_legacy_notnull(model)

        # re-check columns in case the table was just rebuilt above
        existing = {row[1] for row in db.session.execute(text(f"PRAGMA table_info({table_name})"))}
        for col in model.__table__.columns:
            if col.name in existing:
                continue
            col_type = col.type.compile(db.engine.dialect)
            db.session.execute(text(f'ALTER TABLE {table_name} ADD COLUMN "{col.name}" {col_type}'))
            db.session.commit()

    for model in (User, Tour, Staff, HotelRoom, Bus, Booking, CustomRequest, Review, BusSeat):
        sync_table(model)


if __name__ == "__main__":
    with app.app_context():
        db.create_all()
        _ensure_schema()
    host = os.environ.get("TRIPNEST_HOST", "127.0.0.1")
    port = int(os.environ.get("TRIPNEST_PORT", "5000"))
    debug = os.environ.get("TRIPNEST_DEBUG", "1") not in ("0", "false", "False", "")
    app.run(host=host, port=port, debug=debug)