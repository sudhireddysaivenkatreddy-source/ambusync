"""AmbuSync - Smart Ambulance Traffic Management System (Flask application)."""
import hmac
import json
import os
import re
import secrets
import time
from datetime import timedelta
from functools import wraps
from urllib.parse import urlparse

from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, session, url_for
from flask.json.provider import DefaultJSONProvider
from flask_sock import Sock
from psycopg2 import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

import db
import realtime
import services
from config import Config
from services import ServiceError, utcnow

HOME = {"patient": "/citizen", "driver": "/driver", "police": "/police", "hospital": "/hospital", "admin": "/admin"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = services.PHONE_RE
ADMIN_CREATE_ROLES = ("patient", "driver", "police", "admin")

# URL name -> (database role, label, icon). Each portal has its own sign-in and registration page.
PORTALS = {
    "citizen": ("patient", "Citizen", "\U0001F464"),
    "driver": ("driver", "Driver", "\U0001F691"),
    "hospital": ("hospital", "Hospital", "\U0001F3E5"),
    "police": ("police", "Traffic police", "\U0001F6A6"),
    "admin": ("admin", "Administrator", "\u2699\ufe0f"),
}
ROLE_PORTAL = {v[0]: k for k, v in PORTALS.items()}
PORTAL_TEXT = {
    "citizen": ("Request emergency assistance", "Share the situation and pickup details. The nearest available ambulance is assigned automatically.",
                "Sign in to continue to your citizen workspace."),
    "driver": ("Driver response portal", "Receive requests, follow the planned route and update the journey status.",
               "Sign in to continue to your driver workspace."),
    "hospital": ("Hospital coordination portal", "Review incoming patient information and prepare for the ambulance arrival.",
                 "Sign in to continue to your hospital workspace."),
    "police": ("Traffic police portal", "Get an alert for every junction on an ambulance's route and clear the way in time.",
               "Sign in to continue to your traffic police workspace."),
    "admin": ("Administrator portal", "Manage ambulances, drivers, junctions and hospitals, and monitor every request.",
              "Sign in to continue to the administration workspace."),
}


class JSONProvider(DefaultJSONProvider):
    default = staticmethod(realtime.json_default)
    sort_keys = False


app = Flask(__name__)
app.config.from_object(Config)
app.json = JSONProvider(app)
sock = Sock(app)
hub = realtime.hub

_failed_logins = {}   # (ip, email) -> (count, first_failure_time)


# --------------------------------------------------------------------------- helpers

PATH_ROLE = {name: v[0] for name, v in PORTALS.items()}   # "citizen" -> "patient", "driver" -> "driver", ...


def request_role():
    """Which of the logins held by this browser does this request belong to?

    One browser can be signed in to several portals at once (driver in one tab, citizen in another).
    Pages know their portal from the URL; API calls and the WebSocket send it in an X-Portal header / ?portal= value.
    """
    if "role_ctx" not in g:
        logins = session.get("logins") or {}
        seg = request.path.strip("/").split("/", 1)[0]
        if seg in PATH_ROLE:
            role = PATH_ROLE[seg]
        elif seg == "track":                       # shared page: citizens and admins
            want = request.args.get("as", "")
            role = "admin" if want == "admin" else "patient"
            if not want and "patient" not in logins and "admin" in logins:
                role = "admin"
        else:
            role = request.headers.get("X-Portal") or request.args.get("portal")
        if role not in ROLE_PORTAL:
            role = None
        if role is None and len(logins) == 1:      # single login: no ambiguity
            role = next(iter(logins))
        g.role_ctx = role
    return g.role_ctx


def _drop_login(role):
    logins = dict(session.get("logins") or {})
    logins.pop(role, None)
    if logins:
        session["logins"] = logins
    else:
        session.clear()


def current_user():
    if "user" not in g:
        g.user = None
        role = request_role()
        uid = (session.get("logins") or {}).get(role) if role else None
        if uid:
            row = db.fetch_one("SELECT id, name, email, phone, role FROM users WHERE id=%s", (uid,))
            if row and row["role"] == role:
                g.user = row
            else:
                _drop_login(role)
    return g.user


def is_api():
    return request.path.startswith("/api/")


def role_required(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                if is_api():
                    return jsonify(error="Please sign in again."), 401
                return redirect("/{}/login".format(ROLE_PORTAL[roles[0]] if roles else "citizen"))
            if roles and user["role"] not in roles:
                if is_api():
                    return jsonify(error="You do not have access to this."), 403
                return redirect(HOME[user["role"]])
            return fn(*args, **kwargs)
        return wrapper
    return deco


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@app.before_request
def protect_forms():
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
        if not hmac.compare_digest(str(sent), session.get("csrf", "") or "x-none"):
            if is_api():
                return jsonify(error="Security token expired. Please refresh the page."), 400
            abort(400)


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if is_api():
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.context_processor
def inject_globals():
    user = current_user()
    return {
        "csrf_token": csrf_token,
        "user": user,
        "home_url": HOME.get(user["role"], "/") if user else "/",
        "map_cfg": {"center": list(Config.MAP_CENTER), "zoom": Config.MAP_ZOOM},
    }


@app.errorhandler(ServiceError)
def handle_service_error(err):
    return jsonify(error=err.message), err.status


@app.errorhandler(404)
def not_found(_):
    if is_api():
        return jsonify(error="Not found."), 404
    return render_template("error.html", code=404, title="Page not found",
                           text="The page you are looking for does not exist."), 404


@app.errorhandler(400)
def bad_request(_):
    if is_api():
        return jsonify(error="Bad request."), 400
    return render_template("error.html", code=400, title="Please try again",
                           text="Your session security token expired. Go back, refresh the page and retry."), 400


@app.errorhandler(500)
def server_error(_):
    if is_api():
        return jsonify(error="Something went wrong on the server."), 500
    return render_template("error.html", code=500, title="Something went wrong",
                           text="The server hit an unexpected problem. Please try again."), 500


# --------------------------------------------------------------------------- public pages + auth

@app.route("/")
def index():
    return render_template("index.html")


def _validate_account(data, allowed_roles):
    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    phone = str(data.get("phone", "")).strip().replace(" ", "")
    password = str(data.get("password", ""))
    role = str(data.get("role", "patient")).strip()
    if not 2 <= len(name) <= 100:
        return None, "Enter the full name (2 to 100 characters)."
    if not EMAIL_RE.match(email) or len(email) > 150:
        return None, "Enter a valid email address."
    if not PHONE_RE.match(phone):
        return None, "Enter a valid phone number (7 to 15 digits)."
    if len(password) < 8 or not re.search(r"[A-Za-z]", password) or not re.search(r"[0-9]", password):
        return None, "Password must be at least 8 characters and include a letter and a number."
    if role not in allowed_roles:
        return None, "Choose a valid role."
    return {"name": name, "email": email, "phone": phone, "password": password, "role": role}, None


def create_user(acct):
    return db.run("INSERT INTO users (name, email, phone, password_hash, role, created_at) VALUES (%s,%s,%s,%s,%s,%s)",
                  (acct["name"], acct["email"], acct["phone"], generate_password_hash(acct["password"]),
                   acct["role"], utcnow()))


def _portal_or_404(portal):
    if portal not in PORTALS:
        abort(404)
    return PORTALS[portal][0]


def _portal_context(portal):
    heading, side_text, login_text = PORTAL_TEXT[portal]
    return {"portal": portal, "label": PORTALS[portal][1], "icon": PORTALS[portal][2],
            "heading": heading, "side_text": side_text, "login_text": login_text}


@app.route("/login")
def login_redirect():
    return redirect("/citizen/login")


@app.route("/register")
def register_redirect():
    return redirect("/citizen/register")


@app.route("/<portal>/register", methods=["GET", "POST"])
def portal_register(portal):
    role = _portal_or_404(portal)
    if portal == "admin":
        abort(404)
    if current_user():
        return redirect(HOME[current_user()["role"]])
    error, form = None, {}
    if request.method == "POST":
        form = request.form.to_dict()
        form["role"] = role
        acct, error = _validate_account(form, (role,))
        extra = {}
        if not error:
            if form.get("password") != form.get("confirm"):
                error = "The two passwords do not match."
            elif form.get("terms") != "on":
                error = "Please accept the responsible-use statement to continue."
        if not error and portal == "driver":
            licence = str(form.get("licence", "")).strip()
            vehicle = re.sub(r"\s+", " ", str(form.get("vehicle", "")).strip().upper())
            if not re.match(r"^[A-Za-z0-9 /\-]{5,40}$", licence):
                error = "Enter a valid driving licence number."
            elif not 4 <= len(vehicle) <= 20:
                error = "Enter the ambulance / vehicle ID (for example TS09 UA 1234)."
            extra = {"licence": licence, "vehicle": vehicle}
        if not error and portal == "hospital":
            contact = str(form.get("contact", "")).strip()
            address = str(form.get("address", "")).strip()
            if not 2 <= len(contact) <= 100:
                error = "Enter the contact person's name."
            elif not 5 <= len(address) <= 255:
                error = "Enter the hospital address."
            extra = {"contact": contact, "address": address}
        if not error and db.fetch_one("SELECT id FROM users WHERE email=%s", (acct["email"],)):
            error = "An account with this email already exists."
        if not error:
            try:
                with db.cursor() as cur:
                    cur.execute("INSERT INTO users (name, email, phone, password_hash, role, created_at) "
                                "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
                                (acct["name"], acct["email"], acct["phone"],
                                 generate_password_hash(acct["password"]), role, utcnow()))
                    uid = cur.fetchone()["id"]
                    if portal == "driver":
                        cur.execute("INSERT INTO ambulances (reg_number, driver_id, licence_no, approved) "
                                    "VALUES (%s,%s,%s,0)", (extra["vehicle"], uid, extra["licence"]))
                    elif portal == "hospital":
                        cur.execute("INSERT INTO hospitals (name, address, contact_person, phone, user_id) "
                                    "VALUES (%s,%s,%s,%s,%s)",
                                    (acct["name"], extra["address"], extra["contact"], acct["phone"], uid))
            except IntegrityError:
                error = "That email or vehicle ID is already registered."
            else:
                flash("Registration successful. Please sign in.")
                if portal == "driver":
                    flash("An administrator must approve your ambulance before you can go online.")
                elif portal == "hospital":
                    flash("An administrator will confirm your hospital's map location before patients are sent to you.")
                hub.emit({"type": "fleet_changed"}, roles=("admin",))
                return redirect("/{}/login".format(portal))
    return render_template("register.html", error=error, form=form, **_portal_context(portal))


@app.route("/<portal>/login", methods=["GET", "POST"])
def portal_login(portal):
    role = _portal_or_404(portal)
    if current_user():
        return redirect(HOME[current_user()["role"]])
    error, email = None, ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        key = (request.remote_addr, email)
        count, first = _failed_logins.get(key, (0, 0.0))
        if count >= 5 and time.time() - first < 60:
            error = "Too many attempts. Please wait a minute and try again."
        else:
            row = db.fetch_one("SELECT id, role, password_hash FROM users WHERE email=%s", (email,))
            if row and row["role"] == role and check_password_hash(row["password_hash"], password):
                _failed_logins.pop(key, None)
                logins = dict(session.get("logins") or {})
                if not logins:
                    session.clear()          # fresh session (new CSRF token) only when nobody else is signed in
                logins[role] = row["id"]     # other portals open in other tabs stay signed in
                session["logins"] = logins
                csrf_token()
                return redirect(HOME[row["role"]])
            if time.time() - first >= 60:
                count, first = 0, time.time()
            _failed_logins[key] = (count + 1, first or time.time())
            error = "Incorrect email or password for this portal."
    return render_template("login.html", error=error, email=email, **_portal_context(portal))


@app.route("/logout", methods=["POST"])
def logout():
    role = request.form.get("portal") or request_role()
    if role in (session.get("logins") or {}):
        _drop_login(role)                    # signs out only this portal; other tabs stay signed in
    return redirect(url_for("index"))


# --------------------------------------------------------------------------- role pages

@app.route("/citizen")
@role_required("patient")
def citizen_page():
    return render_template("citizen.html", emergency_types=services.EMERGENCY_TYPES)


@app.route("/track/<int:request_id>")
@role_required("patient", "admin")
def track_page(request_id):
    r = services.get_request(request_id)
    user = current_user()
    if not r or (user["role"] == "patient" and r["patient_id"] != user["id"]):
        abort(404)
    return render_template("track.html", request_id=request_id)


@app.route("/driver")
@role_required("driver")
def driver_page():
    return render_template("driver.html")


@app.route("/police")
@role_required("police")
def police_page():
    return render_template("police.html")


@app.route("/hospital")
@role_required("hospital")
def hospital_page():
    return render_template("hospital.html")


@app.route("/admin")
@role_required("admin")
def admin_page():
    return render_template("admin.html")


# --------------------------------------------------------------------------- API: shared

@app.route("/api/hospitals")
@role_required("patient", "admin", "driver", "police")
def api_hospitals():
    return jsonify(db.fetch_all("SELECT id, name, address, lat, lng, phone FROM hospitals WHERE lat IS NOT NULL AND lng IS NOT NULL ORDER BY name"))


@app.route("/api/map-data")
@role_required("patient", "admin", "driver", "police")
def api_map_data():
    return jsonify(
        hospitals=db.fetch_all("SELECT id, name, lat, lng FROM hospitals WHERE lat IS NOT NULL AND lng IS NOT NULL"),
        junctions=db.fetch_all("SELECT id, name, lat, lng, congested FROM junctions"))


# --------------------------------------------------------------------------- API: patient

@app.route("/api/my/requests")
@role_required("patient")
def api_my_requests():
    rows = db.fetch_all(services.REQUEST_SQL + " WHERE r.patient_id=%s ORDER BY r.id DESC LIMIT 20",
                        (current_user()["id"],))
    return jsonify([services.request_view(r, "patient") for r in rows])


@app.route("/api/requests", methods=["POST"])
@role_required("patient")
def api_create_request():
    rid = services.create_request(current_user(), body())
    return jsonify(id=rid, request=services.request_view(services.get_request(rid), "patient")), 201


@app.route("/api/requests/<int:request_id>")
@role_required("patient", "admin", "driver")
def api_request_detail(request_id):
    r = services.get_request(request_id)
    user = current_user()
    if not r:
        abort(404)
    if user["role"] == "patient" and r["patient_id"] != user["id"]:
        abort(404)
    if user["role"] == "driver" and r["driver_id"] != user["id"]:
        abort(404)
    audience = {"patient": "patient", "driver": "driver", "admin": "admin"}[user["role"]]
    alerts = db.fetch_all(services.POLICE_SQL + " WHERE a.request_id=%s "
                          "ORDER BY CASE a.leg WHEN 'pickup' THEN 1 WHEN 'hospital' THEN 2 END, "
                          "a.along_m", (request_id,))
    return jsonify(request=services.request_view(r, audience, with_routes=True),
                   junctions=[services.alert_view(a) for a in alerts])


@app.route("/api/requests/<int:request_id>/cancel", methods=["POST"])
@role_required("patient", "admin")
def api_cancel_request(request_id):
    services.cancel_request(request_id, current_user())
    return jsonify(ok=True)


# --------------------------------------------------------------------------- API: driver

@app.route("/api/driver/state")
@role_required("driver")
def api_driver_state():
    return jsonify(services.driver_state(current_user()["id"]))


@app.route("/api/driver/offers")
@role_required("driver")
def api_driver_offers():
    return jsonify(services.driver_offers(current_user()["id"]))


@app.route("/api/driver/accept", methods=["POST"])
@role_required("driver")
def api_driver_accept():
    try:
        request_id = int(body().get("request_id"))
    except (TypeError, ValueError):
        raise ServiceError("Choose a request to accept.")
    services.accept_request(current_user()["id"], request_id)
    return jsonify(services.driver_state(current_user()["id"]))


@app.route("/api/driver/availability", methods=["POST"])
@role_required("driver")
def api_driver_availability():
    services.set_availability(current_user()["id"], bool(body().get("online")))
    return jsonify(services.driver_state(current_user()["id"]))


@app.route("/api/driver/action", methods=["POST"])
@role_required("driver")
def api_driver_action():
    services.driver_action(current_user()["id"], str(body().get("action", "")))
    return jsonify(services.driver_state(current_user()["id"]))


@app.route("/api/driver/routes/refresh", methods=["POST"])
@role_required("driver")
def api_driver_refresh_routes():
    services.refresh_routes(current_user()["id"])
    return jsonify(services.driver_state(current_user()["id"]))


@app.route("/api/driver/alternatives")
@role_required("driver")
def api_driver_alternatives():
    return jsonify(services.get_alternatives(current_user()["id"]))


@app.route("/api/driver/route", methods=["POST"])
@role_required("driver")
def api_driver_route():
    services.apply_alternative(current_user()["id"], body().get("index"))
    return jsonify(services.driver_state(current_user()["id"]))


# --------------------------------------------------------------------------- API: police

@app.route("/api/police/alerts")
@role_required("police")
def api_police_alerts():
    uid = current_user()["id"]
    return jsonify(active=services.police_duty_state(uid), alerts=services.police_alerts(uid),
                   junctions=db.fetch_all("SELECT id, name, lat, lng, congested, congestion_note FROM junctions "
                                          "WHERE police_id=%s ORDER BY name", (uid,)),
                   unassigned=services.unassigned_junctions())


@app.route("/api/police/junctions", methods=["POST"])
@role_required("police")
def api_police_add_junction():
    jid = services.police_add_junction(current_user(), body())
    return jsonify(id=jid), 201


@app.route("/api/police/junctions/<int:junction_id>", methods=["PATCH"])
@role_required("police")
def api_police_update_junction(junction_id):
    services.police_update_junction(current_user(), junction_id, body())
    return jsonify(ok=True)


@app.route("/api/police/junctions/<int:junction_id>/claim", methods=["POST"])
@role_required("police")
def api_police_claim_junction(junction_id):
    services.police_claim_junction(current_user(), junction_id)
    return jsonify(ok=True)


@app.route("/api/police/junctions/<int:junction_id>/release", methods=["POST"])
@role_required("police")
def api_police_release_junction(junction_id):
    services.police_release_junction(current_user(), junction_id)
    return jsonify(ok=True)


@app.route("/api/police/duty", methods=["POST"])
@role_required("police")
def api_police_duty():
    active = services.set_police_duty(current_user(), bool(body().get("active")))
    return jsonify(active=active)


@app.route("/api/alerts/<int:alert_id>/ack", methods=["POST"])
@role_required("police", "admin")
def api_ack_alert(alert_id):
    services.acknowledge_alert(alert_id, current_user())
    return jsonify(ok=True)


@app.route("/api/junctions/<int:junction_id>/congestion", methods=["POST"])
@role_required("police", "admin")
def api_congestion(junction_id):
    data = body()
    services.set_congestion(junction_id, bool(data.get("congested")), data.get("note"), current_user())
    return jsonify(ok=True)


# --------------------------------------------------------------------------- API: hospital portal

def _my_hospital():
    return db.fetch_one("SELECT id, name, address, lat, lng, phone, contact_person FROM hospitals WHERE user_id=%s",
                        (current_user()["id"],))


@app.route("/api/hospital/board")
@role_required("hospital")
def api_hospital_board():
    h = _my_hospital()
    if not h:
        return jsonify(hospital=None, requests=[])
    h["approved"] = h["lat"] is not None and h["lng"] is not None
    since = utcnow() - timedelta(hours=2)
    rows = db.fetch_all(services.REQUEST_SQL + " WHERE r.hospital_id=%s AND (r.status IN "
                        "('assigned','to_pickup','to_hospital') OR (r.status='completed' AND r.completed_at > %s)) "
                        "ORDER BY r.id DESC", (h["id"], since))
    return jsonify(hospital=h, requests=[services.request_view(r, "hospital") for r in rows])


# --------------------------------------------------------------------------- API: admin

def _admin_overview():
    stats = {row["status"]: row["n"] for row in db.fetch_all("SELECT status, COUNT(*) AS n FROM requests GROUP BY status")}
    amb_stats = {row["status"]: row["n"] for row in
                 db.fetch_all("SELECT status, COUNT(*) AS n FROM ambulances GROUP BY status")}
    reqs = db.fetch_all(services.REQUEST_SQL + " ORDER BY r.id DESC LIMIT 60")
    return {
        "stats": {"requests": stats, "ambulances": amb_stats,
                  "users": {row["role"]: row["n"] for row in
                            db.fetch_all("SELECT role, COUNT(*) AS n FROM users GROUP BY role")}},
        "requests": [services.request_view(r, "admin") for r in reqs],
        "ambulances": db.fetch_all(
            "SELECT a.id, a.reg_number, a.type, a.status, a.lat, a.lng, a.last_seen, a.driver_id, a.approved, a.licence_no, "
            "u.name AS driver_name "
            "FROM ambulances a LEFT JOIN users u ON u.id=a.driver_id ORDER BY a.reg_number"),
        "users": db.fetch_all("SELECT id, name, email, phone, role, created_at FROM users ORDER BY role, name"),
        "junctions": db.fetch_all(
            "SELECT j.id, j.name, j.lat, j.lng, j.police_id, j.congested, j.congestion_note, u.name AS police_name, "
            "COALESCE(pd.active, 0) AS police_active "
            "FROM junctions j LEFT JOIN users u ON u.id=j.police_id "
            "LEFT JOIN police_duty pd ON pd.user_id=j.police_id ORDER BY j.name"),
        "hospitals": db.fetch_all(
            "SELECT h.id, h.name, h.address, h.contact_person, h.phone, h.lat, h.lng, h.user_id, u.name AS user_name, "
            "u.email AS user_email FROM hospitals h LEFT JOIN users u ON u.id=h.user_id ORDER BY h.name"),
        "events": db.fetch_all("SELECT id, request_id, kind, message, created_at FROM events ORDER BY id DESC LIMIT 50"),
    }


@app.route("/api/admin/overview")
@role_required("admin")
def api_admin_overview():
    return jsonify(_admin_overview())


def _num(data, key, lo, hi):
    try:
        v = float(data.get(key))
    except (TypeError, ValueError):
        raise ServiceError("Enter a valid {}.".format(key))
    if not lo <= v <= hi:
        raise ServiceError("{} must be between {} and {}.".format(key, lo, hi))
    return v


@app.route("/api/admin/users", methods=["POST"])
@role_required("admin")
def api_admin_create_user():
    acct, error = _validate_account(body(), ADMIN_CREATE_ROLES)
    if error:
        raise ServiceError(error)
    try:
        uid = create_user(acct)
    except IntegrityError:
        raise ServiceError("An account with this email already exists.", 409)
    return jsonify(id=uid), 201


@app.route("/api/admin/ambulances", methods=["POST"])
@role_required("admin")
def api_admin_create_ambulance():
    data = body()
    reg = re.sub(r"\s+", " ", str(data.get("reg_number", "")).strip().upper())
    atype = str(data.get("type", "BLS")).upper()
    if not 4 <= len(reg) <= 20:
        raise ServiceError("Enter a valid registration number.")
    if atype not in ("BLS", "ALS", "ICU"):
        raise ServiceError("Choose BLS, ALS or ICU.")
    driver_id = _link_driver(data.get("driver_id"), None)
    try:
        aid = db.run("INSERT INTO ambulances (reg_number, type, driver_id, approved) VALUES (%s,%s,%s,1)",
                     (reg, atype, driver_id))
    except IntegrityError:
        raise ServiceError("An ambulance with this registration number already exists.", 409)
    hub.emit({"type": "fleet_changed"}, roles=("admin",))
    return jsonify(id=aid), 201


def _link_driver(value, ambulance_id):
    if value in (None, "", 0, "0"):
        return None
    try:
        driver_id = int(value)
    except (TypeError, ValueError):
        raise ServiceError("Choose a valid driver.")
    row = db.fetch_one("SELECT id FROM users WHERE id=%s AND role='driver'", (driver_id,))
    if not row:
        raise ServiceError("Choose a valid driver.")
    other = db.fetch_one("SELECT id FROM ambulances WHERE driver_id=%s", (driver_id,))
    if other and other["id"] != ambulance_id:
        raise ServiceError("That driver is already linked to another ambulance.", 409)
    return driver_id


@app.route("/api/admin/ambulances/<int:ambulance_id>", methods=["PATCH", "DELETE"])
@role_required("admin")
def api_admin_ambulance(ambulance_id):
    amb = db.fetch_one("SELECT * FROM ambulances WHERE id=%s", (ambulance_id,))
    if not amb:
        abort(404)
    if amb["status"] == "busy":
        raise ServiceError("This ambulance is on an active trip.", 409)
    if request.method == "DELETE":
        db.run("DELETE FROM ambulances WHERE id=%s", (ambulance_id,))
    else:
        data = body()
        driver_id = _link_driver(data.get("driver_id"), ambulance_id) if "driver_id" in data else amb["driver_id"]
        atype = str(data.get("type", amb["type"])).upper()
        if atype not in ("BLS", "ALS", "ICU"):
            raise ServiceError("Choose BLS, ALS or ICU.")
        approved = int(bool(data.get("approved"))) if "approved" in data else amb["approved"]
        status = amb["status"] if (driver_id and approved) else "offline"
        db.run("UPDATE ambulances SET driver_id=%s, type=%s, status=%s, approved=%s WHERE id=%s",
               (driver_id, atype, status, approved, ambulance_id))
    hub.emit({"type": "fleet_changed"}, roles=("admin",))
    return jsonify(ok=True)


@app.route("/api/admin/junctions", methods=["POST"])
@role_required("admin")
def api_admin_create_junction():
    data = body()
    name = str(data.get("name", "")).strip()
    if not 2 <= len(name) <= 120:
        raise ServiceError("Enter a junction name.")
    lat, lng = _num(data, "lat", -90, 90), _num(data, "lng", -180, 180)
    police_id = _link_police(data.get("police_id"))
    jid = db.run("INSERT INTO junctions (name, lat, lng, police_id) VALUES (%s,%s,%s,%s)", (name, lat, lng, police_id))
    hub.emit({"type": "fleet_changed"}, roles=("admin",))
    return jsonify(id=jid), 201


def _link_police(value):
    if value in (None, "", 0, "0"):
        return None
    try:
        pid = int(value)
    except (TypeError, ValueError):
        raise ServiceError("Choose a valid police officer.")
    if not db.fetch_one("SELECT id FROM users WHERE id=%s AND role='police'", (pid,)):
        raise ServiceError("Choose a valid police officer.")
    return pid


@app.route("/api/admin/junctions/<int:junction_id>", methods=["PATCH", "DELETE"])
@role_required("admin")
def api_admin_junction(junction_id):
    j = db.fetch_one("SELECT * FROM junctions WHERE id=%s", (junction_id,))
    if not j:
        abort(404)
    if request.method == "DELETE":
        busy = db.fetch_one("SELECT a.id FROM junction_alerts a JOIN requests r ON r.id=a.request_id "
                            "WHERE a.junction_id=%s AND r.status IN ('assigned','to_pickup','to_hospital') "
                            "AND a.status<>'cleared' LIMIT 1", (junction_id,))
        if busy:
            raise ServiceError("An ambulance is currently routed through this junction.", 409)
        db.run("DELETE FROM junctions WHERE id=%s", (junction_id,))
    else:
        data = body()
        police_id = _link_police(data.get("police_id")) if "police_id" in data else j["police_id"]
        name = str(data.get("name", j["name"])).strip()
        if not 2 <= len(name) <= 120:
            raise ServiceError("Enter a junction name.")
        db.run("UPDATE junctions SET police_id=%s, name=%s WHERE id=%s", (police_id, name, junction_id))
        services.notify_police([junction_id])
    hub.emit({"type": "fleet_changed"}, roles=("admin",))
    return jsonify(ok=True)


@app.route("/api/admin/hospitals", methods=["POST"])
@role_required("admin")
def api_admin_create_hospital():
    data = body()
    name = str(data.get("name", "")).strip()
    phone = str(data.get("phone", "") or "").strip().replace(" ", "")
    if not 2 <= len(name) <= 150:
        raise ServiceError("Enter the hospital name.")
    if phone and not PHONE_RE.match(phone):
        raise ServiceError("Enter a valid hospital phone number.")
    lat, lng = _num(data, "lat", -90, 90), _num(data, "lng", -180, 180)
    user_id = _link_hospital_user(data.get("user_id"), None)
    hid = db.run("INSERT INTO hospitals (name, address, lat, lng, phone, user_id) VALUES (%s,%s,%s,%s,%s,%s)",
                 (name, str(data.get("address", "") or "").strip()[:255] or None, lat, lng, phone or None, user_id))
    hub.emit({"type": "fleet_changed"}, roles=("admin",))
    return jsonify(id=hid), 201


def _link_hospital_user(value, hospital_id):
    if value in (None, "", 0, "0"):
        return None
    try:
        uid = int(value)
    except (TypeError, ValueError):
        raise ServiceError("Choose a valid hospital account.")
    if not db.fetch_one("SELECT id FROM users WHERE id=%s AND role='hospital'", (uid,)):
        raise ServiceError("Choose a valid hospital account.")
    other = db.fetch_one("SELECT id FROM hospitals WHERE user_id=%s", (uid,))
    if other and other["id"] != hospital_id:
        raise ServiceError("That hospital account is already linked to another hospital.", 409)
    return uid


@app.route("/api/admin/hospitals/<int:hospital_id>", methods=["PATCH"])
@role_required("admin")
def api_admin_update_hospital(hospital_id):
    h = db.fetch_one("SELECT * FROM hospitals WHERE id=%s", (hospital_id,))
    if not h:
        abort(404)
    data = body()
    lat, lng = h["lat"], h["lng"]
    if "lat" in data or "lng" in data:
        lat, lng = _num(data, "lat", -90, 90), _num(data, "lng", -180, 180)
    user_id = _link_hospital_user(data.get("user_id"), hospital_id) if "user_id" in data else h["user_id"]
    db.run("UPDATE hospitals SET lat=%s, lng=%s, user_id=%s WHERE id=%s", (lat, lng, user_id, hospital_id))
    hub.emit({"type": "fleet_changed"}, roles=("admin",))
    return jsonify(ok=True)


@app.route("/api/admin/requests/<int:request_id>/assign", methods=["POST"])
@role_required("admin")
def api_admin_assign(request_id):
    try:
        amb_id = int(body().get("ambulance_id"))
    except (TypeError, ValueError):
        raise ServiceError("Choose an ambulance.")
    services.admin_assign(request_id, amb_id)
    return jsonify(ok=True)


# --------------------------------------------------------------------------- WebSocket

@sock.route("/ws")
def ws_endpoint(ws):
    origin = request.headers.get("Origin")
    if origin and urlparse(origin).netloc != request.host:
        app.logger.warning("WebSocket origin rejected: origin=%r host=%r", origin, request.host)
        ws.close(reason=1008, message="Origin not allowed")
        return
    client = None
    user = current_user()
    if user and user["role"] == "hospital":
        h = db.fetch_one("SELECT id FROM hospitals WHERE user_id=%s", (user["id"],))
        client = realtime.Client(ws, user_id=user["id"], role="hospital", hospital_id=h["id"] if h else None)
    elif user:
        client = realtime.Client(ws, user_id=user["id"], role=user["role"])
    if client is None:
        ws.close(reason=1008, message="Not signed in")
        return
    hub.add(client)
    try:
        client.send(realtime.dumps({"type": "hello", "role": client.role}))
        while True:
            raw = ws.receive(timeout=25)
            if raw is None:
                client.send('{"type":"ping"}')
                continue
            _handle_ws_message(client, raw)
    except Exception:
        pass
    finally:
        hub.remove(client)


def _handle_ws_message(client, raw):
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        return
    if not isinstance(msg, dict) or msg.get("type") != "location" or client.role != "driver":
        return
    now = time.time()
    if now - client.last_location_at < 0.4:
        return
    try:
        lat, lng = float(msg.get("lat")), float(msg.get("lng"))
    except (TypeError, ValueError):
        return
    if not (-90 <= lat <= 90 and -180 <= lng <= 180) or lat != lat or lng != lng:
        return
    client.last_location_at = now
    try:
        services.on_location(client.user_id, lat, lng)
    except Exception:
        app.logger.exception("location update failed")


if __name__ == "__main__":
    db.init_pool()
    services.ensure_tables()
    app.run(host=os.environ.get("AMBUSYNC_HOST", "127.0.0.1"), port=int(os.environ.get("AMBUSYNC_PORT", "5000")),
            debug=os.environ.get("AMBUSYNC_DEBUG") == "1", threaded=True)
