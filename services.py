"""AmbuSync business logic: dispatch, live tracking, junction alerts, hospital updates."""
import json
import re
import time
from datetime import timedelta, datetime, timezone
from functools import lru_cache

import db
import geo
import realtime
import routing
from config import Config as C

hub = realtime.hub

ACTIVE = ("assigned", "to_pickup", "to_hospital")
EMERGENCY_TYPES = [
    "Cardiac emergency", "Road accident", "Stroke", "Breathing difficulty",
    "Pregnancy / delivery", "Severe bleeding / trauma", "Burns", "Poisoning", "Other",
]
SEVERITIES = ("critical", "serious", "moderate")
PHONE_RE = re.compile(r"^\+?[0-9]{7,15}$")
ALT_CACHE = {}


class ServiceError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def ensure_tables():
    """Creates tables added after the first release, so older databases keep working."""
    db.run("CREATE TABLE IF NOT EXISTS police_duty (user_id INT PRIMARY KEY, active SMALLINT NOT NULL DEFAULT 0, "
           "updated_at TIMESTAMP NOT NULL, FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE)")


@lru_cache(maxsize=128)
def _parse_route(raw):
    return geo.Route.from_json(raw)


def get_route(raw):
    return _parse_route(raw) if raw else None


def fmt_eta(seconds):
    if seconds is None:
        return "unknown"
    seconds = int(max(0, round(seconds)))
    return "{}:{:02d}".format(seconds // 60, seconds % 60)


# --------------------------------------------------------------------------- events

def log_event(request_id, kind, message):
    now = utcnow()
    eid = db.run("INSERT INTO events (request_id, kind, message, created_at) VALUES (%s,%s,%s,%s)",
                 (request_id, kind, message[:300], now))
    hub.emit({"type": "event", "event": {"id": eid, "request_id": request_id, "kind": kind,
                                         "message": message[:300], "created_at": now}}, roles=("admin",))


# --------------------------------------------------------------------------- loading + views

REQUEST_SQL = """
SELECT r.*, h.name AS hospital_name, h.lat AS hospital_lat, h.lng AS hospital_lng, h.phone AS hospital_phone,
       a.reg_number, a.type AS ambulance_type, a.lat AS amb_lat, a.lng AS amb_lng, a.driver_id,
       u.name AS driver_name, u.phone AS driver_phone
FROM requests r
JOIN hospitals h ON h.id = r.hospital_id
LEFT JOIN ambulances a ON a.id = r.ambulance_id
LEFT JOIN users u ON u.id = a.driver_id
"""


def get_request(request_id):
    return db.fetch_one(REQUEST_SQL + " WHERE r.id=%s", (request_id,))


def all_junctions():
    return db.fetch_all("SELECT id, name, lat, lng, police_id, congested FROM junctions")


def _remaining(route, progress):
    if not route or route.length <= 0:
        return None, None
    frac = max(0.0, 1.0 - progress / route.length)
    return route.length * frac, route.duration * frac


def metrics(r):
    """Remaining distance and ETAs for a request row."""
    st = r["status"]
    prog = r["progress_m"] or 0.0
    p1, p2 = get_route(r["route_pickup"]), get_route(r["route_hospital"])
    out = {"leg": None, "remaining_m": None, "leg_eta_s": None, "eta_pickup_s": None, "eta_hospital_s": None}
    if st in ("assigned", "to_pickup"):
        m1, s1 = _remaining(p1, prog)
        _, s2 = _remaining(p2, 0.0)
        out.update(leg="pickup", remaining_m=m1, leg_eta_s=s1, eta_pickup_s=s1,
                   eta_hospital_s=(s1 + s2) if (s1 is not None and s2 is not None) else None)
    elif st == "to_hospital":
        m2, s2 = _remaining(p2, prog)
        out.update(leg="hospital", remaining_m=m2, leg_eta_s=s2, eta_hospital_s=s2)
    return out


def request_view(r, audience, with_routes=False):
    """audience: patient | driver | admin | hospital. Hospitals never get phone numbers or locations."""
    v = {
        "id": r["id"], "status": r["status"], "hospital_status": r["hospital_status"],
        "patient_name": r["patient_name"], "patient_age": r["patient_age"],
        "emergency_type": r["emergency_type"], "severity": r["severity"], "notes": r["notes"],
        "created_at": r["created_at"], "assigned_at": r["assigned_at"],
        "picked_up_at": r["picked_up_at"], "completed_at": r["completed_at"],
        "progress_m": r["progress_m"], "metrics": metrics(r),
        "hospital": {"id": r["hospital_id"], "name": r["hospital_name"]},
        "ambulance": None,
    }
    if r["ambulance_id"]:
        v["ambulance"] = {"id": r["ambulance_id"], "reg_number": r["reg_number"], "type": r["ambulance_type"]}
    if audience == "hospital":
        if r["ambulance_id"]:
            v["ambulance"].update(lat=r["amb_lat"], lng=r["amb_lng"])
        return v
    v["hospital"].update(lat=r["hospital_lat"], lng=r["hospital_lng"], phone=r["hospital_phone"])
    v["pickup"] = {"lat": r["pickup_lat"], "lng": r["pickup_lng"], "address": r["pickup_address"]}
    v["contact_phone"] = r["contact_phone"]
    if r["ambulance_id"]:
        v["ambulance"].update(lat=r["amb_lat"], lng=r["amb_lng"])
        v["driver"] = {"name": r["driver_name"], "phone": r["driver_phone"]}
    if with_routes:
        v["routes"] = {
            "pickup": json.loads(r["route_pickup"]) if r["route_pickup"] else None,
            "hospital": json.loads(r["route_hospital"]) if r["route_hospital"] else None,
        }
    return v


def broadcast_request(request_id):
    r = get_request(request_id)
    if not r:
        return
    hub.emit({"type": "request_update", "request": request_view(r, "patient")}, users={r["patient_id"]})
    if r["driver_id"]:
        hub.emit({"type": "request_update", "request": request_view(r, "driver")}, users={r["driver_id"]})
    hub.emit({"type": "request_update", "request": request_view(r, "admin")}, roles=("admin",))
    hub.emit({"type": "request_update", "request": request_view(r, "hospital")}, hospital_id=r["hospital_id"])


# --------------------------------------------------------------------------- junction alerts

def notify_police(junction_ids):
    junction_ids = [int(j) for j in junction_ids]
    if not junction_ids:
        return
    marks = ",".join(["%s"] * len(junction_ids))
    rows = db.fetch_all("SELECT DISTINCT j.police_id FROM junctions j JOIN police_duty d "
                        "ON d.user_id=j.police_id AND d.active=1 WHERE j.id IN ({})".format(marks), junction_ids)
    users = {x["police_id"] for x in rows if x["police_id"]}
    hub.emit({"type": "alerts_changed"}, users=users, roles=("admin",))


# --------------------------------------------------------------------------- police duty (go active)

def active_police_ids():
    return {x["user_id"] for x in db.fetch_all("SELECT user_id FROM police_duty WHERE active=1")}


def police_duty_state(user_id):
    row = db.fetch_one("SELECT active FROM police_duty WHERE user_id=%s", (user_id,))
    return bool(row and row["active"])


def set_police_duty(user, active):
    now = utcnow()
    flag = 1 if active else 0
    db.run("INSERT INTO police_duty (user_id, active, updated_at) VALUES (%s,%s,%s) "
           "ON CONFLICT (user_id) DO UPDATE SET active=EXCLUDED.active, updated_at=EXCLUDED.updated_at",
           (user["id"], flag, now))
    log_event(None, "duty", "{} is now {}".format(user["name"], "on duty (active)" if active else "off duty"))
    hub.emit({"type": "fleet_changed"}, roles=("admin",))
    return bool(active)


POLICE_SQL = """
SELECT a.id, a.request_id, a.junction_id, a.leg, a.along_m, a.direction, a.status, a.acknowledged,
       a.alerted_at, a.cleared_at,
       j.name AS junction_name, j.lat AS j_lat, j.lng AS j_lng, j.congested, j.congestion_note, j.police_id,
       r.status AS rstatus, r.progress_m, r.route_pickup, r.route_hospital, r.severity, r.emergency_type,
       h.name AS hospital_name, am.reg_number
FROM junction_alerts a
JOIN junctions j ON j.id = a.junction_id
JOIN requests r ON r.id = a.request_id
JOIN hospitals h ON h.id = r.hospital_id
LEFT JOIN ambulances am ON am.id = r.ambulance_id
"""


def alert_eta(a):
    """(remaining_m, eta_s) until the ambulance reaches this junction."""
    if a["status"] == "cleared" or a["rstatus"] not in ACTIVE:
        return None, None
    prog = a["progress_m"] or 0.0
    p1, p2 = get_route(a["route_pickup"]), get_route(a["route_hospital"])
    if a["leg"] == "pickup":
        if not p1 or p1.length <= 0:
            return None, None
        rem = max(0.0, a["along_m"] - prog)
        return rem, rem / p1.length * p1.duration
    if not p2 or p2.length <= 0:
        return None, None
    if a["rstatus"] == "to_hospital":
        rem = max(0.0, a["along_m"] - prog)
        return rem, rem / p2.length * p2.duration
    _, s1 = _remaining(p1, prog)
    if s1 is None:
        return a["along_m"], None
    return a["along_m"], s1 + a["along_m"] / p2.length * p2.duration


def alert_view(a):
    rem, eta = alert_eta(a)
    return {
        "id": a["id"], "request_id": a["request_id"], "junction_id": a["junction_id"],
        "junction_name": a["junction_name"], "lat": a["j_lat"], "lng": a["j_lng"],
        "status": a["status"], "acknowledged": bool(a["acknowledged"]), "direction": a["direction"],
        "leg": a["leg"], "remaining_m": rem, "eta_s": eta, "congested": bool(a["congested"]),
        "ambulance": a["reg_number"], "severity": a["severity"], "emergency_type": a["emergency_type"],
        "hospital": a["hospital_name"], "alerted_at": a["alerted_at"], "cleared_at": a["cleared_at"],
    }


def police_alerts(user_id):
    since = utcnow() - timedelta(minutes=30)
    rows = db.fetch_all(POLICE_SQL + " WHERE j.police_id=%s AND (a.status<>'cleared' OR a.cleared_at > %s)",
                        (user_id, since))
    views = [alert_view(a) for a in rows]
    big = 10 ** 9
    order = {"approaching": 0, "scheduled": 1, "cleared": 2}
    views.sort(key=lambda v: (order[v["status"]], v["eta_s"] if v["eta_s"] is not None else big,
                              -(v["id"])))
    return views


def refresh_alerts(r):
    """Move junction alerts forward (scheduled -> approaching -> cleared) for a moving ambulance."""
    if r["status"] not in ("to_pickup", "to_hospital"):
        return
    leg = "pickup" if r["status"] == "to_pickup" else "hospital"
    route = get_route(r["route_pickup"] if leg == "pickup" else r["route_hospital"])
    if not route:
        return
    prog = r["progress_m"] or 0.0
    rows = db.fetch_all(
        "SELECT a.*, j.name AS jname, j.police_id FROM junction_alerts a JOIN junctions j ON j.id=a.junction_id "
        "WHERE a.request_id=%s AND a.leg=%s AND a.status<>'cleared' ORDER BY a.along_m", (r["id"], leg))
    changed, eta_by_police = set(), {}
    now = utcnow()
    on_duty = active_police_ids()
    for a in rows:
        remaining = a["along_m"] - prog
        if remaining <= -C.JUNCTION_PASS_M:
            db.run("UPDATE junction_alerts SET status='cleared', cleared_at=%s WHERE id=%s", (now, a["id"]))
            log_event(r["id"], "junction", "Ambulance {} crossed {}".format(r["reg_number"], a["jname"]))
            changed.add(a["junction_id"])
        elif remaining <= C.ALERT_DISTANCE_M:
            eta_s = max(0.0, remaining) / route.length * route.duration if route.length > 0 else None
            if a["status"] == "scheduled":
                db.run("UPDATE junction_alerts SET status='approaching', alerted_at=%s WHERE id=%s", (now, a["id"]))
                if a["police_id"] in on_duty:
                    log_event(r["id"], "police", "Traffic police alerted at {}: ambulance {} {} (ETA {})".format(
                        a["jname"], r["reg_number"], a["direction"], fmt_eta(eta_s)))
                else:
                    log_event(r["id"], "police", "No officer is on duty at {}: ambulance {} {} (ETA {}). "
                              "The alert is waiting.".format(a["jname"], r["reg_number"], a["direction"], fmt_eta(eta_s)))
                changed.add(a["junction_id"])
            if a["police_id"] and a["police_id"] in on_duty:
                eta_by_police.setdefault(a["police_id"], []).append(
                    {"id": a["id"], "eta_s": eta_s, "remaining_m": max(0.0, remaining)})
    if changed:
        notify_police(changed)
    for pid, items in eta_by_police.items():
        hub.emit({"type": "alert_eta", "items": items}, users={pid})


def save_leg(request_id, leg, route, hits, reset_progress=False):
    """Store a route for one leg and rebuild that leg's junction alerts. Returns affected junction ids."""
    col = "route_pickup" if leg == "pickup" else "route_hospital"
    affected = set()
    with db.cursor() as cur:
        if reset_progress:
            cur.execute("UPDATE requests SET {}=%s, progress_m=0 WHERE id=%s".format(col),
                        (json.dumps(route), request_id))
        else:
            cur.execute("UPDATE requests SET {}=%s WHERE id=%s".format(col), (json.dumps(route), request_id))
        cur.execute("SELECT junction_id FROM junction_alerts WHERE request_id=%s AND leg=%s AND status='cleared'",
                    (request_id, leg))
        done = {x["junction_id"] for x in cur.fetchall()}
        cur.execute("SELECT junction_id FROM junction_alerts WHERE request_id=%s AND leg=%s AND status<>'cleared'",
                    (request_id, leg))
        affected |= {x["junction_id"] for x in cur.fetchall()}
        cur.execute("DELETE FROM junction_alerts WHERE request_id=%s AND leg=%s AND status<>'cleared'",
                    (request_id, leg))
        for h in hits:
            jid = h["junction"]["id"]
            if jid in done:
                continue
            cur.execute("INSERT INTO junction_alerts (request_id, junction_id, leg, along_m, direction) "
                        "VALUES (%s,%s,%s,%s,%s)", (request_id, jid, leg, h["along_m"], h["direction"]))
            affected.add(jid)
    return affected


def plan_leg(r, leg, origin, junctions, reset_progress=False):
    target = (r["pickup_lat"], r["pickup_lng"]) if leg == "pickup" else (r["hospital_lat"], r["hospital_lng"])
    routes = routing.fetch_routes([origin, target])
    chosen = routing.best(routing.evaluate(routes, junctions))
    affected = save_leg(r["id"], leg, chosen["route"], chosen["hits"], reset_progress)
    return chosen, affected


def plan_routes(request_id, only_missing=False):
    """Plan ambulance->pickup and pickup->hospital. Returns a list of problems (empty = all good)."""
    r = get_request(request_id)
    junctions = all_junctions()
    problems, affected = [], set()
    on_hospital_leg = r["status"] == "to_hospital"
    if not on_hospital_leg and not (only_missing and r["route_pickup"]):
        if r["amb_lat"] is None:
            problems.append("Ambulance location is not known yet")
        else:
            try:
                _, aff = plan_leg(r, "pickup", (r["amb_lat"], r["amb_lng"]), junctions)
                affected |= aff
            except routing.RoutingError as exc:
                problems.append(str(exc))
    if not (only_missing and r["route_hospital"]):
        if on_hospital_leg:
            origin = (r["amb_lat"], r["amb_lng"]) if r["amb_lat"] is not None else (r["pickup_lat"], r["pickup_lng"])
        else:
            origin = (r["pickup_lat"], r["pickup_lng"])
        try:
            _, aff = plan_leg(r, "hospital", origin, junctions, reset_progress=on_hospital_leg)
            affected |= aff
        except routing.RoutingError as exc:
            problems.append(str(exc))
    notify_police(affected)
    return problems


# --------------------------------------------------------------------------- requests

def create_request(user, data):
    name = str(data.get("patient_name", "")).strip()
    phone = str(data.get("contact_phone", "")).strip().replace(" ", "")
    etype = str(data.get("emergency_type", "")).strip()
    severity = str(data.get("severity", "")).strip().lower()
    notes = str(data.get("notes", "") or "").strip()
    address = str(data.get("pickup_address", "") or "").strip()
    try:
        age = int(data.get("patient_age"))
        lat, lng = float(data.get("pickup_lat")), float(data.get("pickup_lng"))
        hospital_id = int(data.get("hospital_id"))
    except (TypeError, ValueError):
        raise ServiceError("Please fill in all required fields correctly.")
    if not name or len(name) > 100:
        raise ServiceError("Patient name is required (max 100 characters).")
    if not 0 <= age <= 120:
        raise ServiceError("Patient age must be between 0 and 120.")
    if not PHONE_RE.match(phone):
        raise ServiceError("Enter a valid contact number (7 to 15 digits).")
    if etype not in EMERGENCY_TYPES:
        raise ServiceError("Choose an emergency type from the list.")
    if severity not in SEVERITIES:
        raise ServiceError("Choose how severe the emergency is.")
    if len(notes) > 500:
        raise ServiceError("Notes are limited to 500 characters.")
    if not (-90 <= lat <= 90 and -180 <= lng <= 180) or (lat == 0 and lng == 0):
        raise ServiceError("Pick the pickup location on the map.")
    if not db.fetch_one("SELECT id FROM hospitals WHERE id=%s AND lat IS NOT NULL AND lng IS NOT NULL", (hospital_id,)):
        raise ServiceError("Choose a destination hospital.")
    if db.fetch_one("SELECT id FROM requests WHERE patient_id=%s AND status IN "
                    "('pending','assigned','to_pickup','to_hospital')", (user["id"],)):
        raise ServiceError("You already have an active ambulance request.", 409)

    rid = db.run(
        "INSERT INTO requests (patient_id, patient_name, patient_age, contact_phone, emergency_type, severity, notes, "
        "pickup_lat, pickup_lng, pickup_address, hospital_id, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (user["id"], name, age, phone, etype, severity, notes or None, lat, lng, address[:255] or None,
         hospital_id, utcnow()))
    log_event(rid, "request", "Request #{} created: {} ({}) for {}".format(rid, etype, severity, name))
    broadcast_request(rid)
    if C.AUTO_DISPATCH:
        dispatch_pending()
    else:
        notify_offers(rid)
    return rid


def try_dispatch(request_id, ambulance_id=None):
    """Returns 'assigned', 'no_ambulance' or 'skipped'."""
    with db.cursor() as cur:
        cur.execute("SELECT * FROM requests WHERE id=%s FOR UPDATE", (request_id,))
        r = cur.fetchone()
        if not r or r["status"] != "pending":
            return "skipped"
        if ambulance_id:
            cur.execute("SELECT * FROM ambulances WHERE id=%s AND status='available' AND driver_id IS NOT NULL "
                        "AND approved=1 FOR UPDATE", (ambulance_id,))
            amb = cur.fetchone()
        else:
            cur.execute("SELECT * FROM ambulances WHERE status='available' AND driver_id IS NOT NULL AND approved=1 "
                        "AND lat IS NOT NULL AND lng IS NOT NULL FOR UPDATE")
            amb = min(cur.fetchall(),
                      key=lambda a: geo.haversine(a["lat"], a["lng"], r["pickup_lat"], r["pickup_lng"]),
                      default=None)
        if not amb:
            return "no_ambulance"
        now = utcnow()
        cur.execute("UPDATE ambulances SET status='busy' WHERE id=%s", (amb["id"],))
        cur.execute("UPDATE requests SET ambulance_id=%s, status='assigned', assigned_at=%s, "
                    "hospital_status='notified', hospital_notified_at=%s, progress_m=0 WHERE id=%s",
                    (amb["id"], now, now, request_id))
    problems = plan_routes(request_id)
    r = get_request(request_id)
    log_event(request_id, "dispatch", "Ambulance {} assigned to request #{}".format(r["reg_number"], request_id))
    log_event(request_id, "hospital", "{} notified: {} ({}) incoming".format(
        r["hospital_name"], r["emergency_type"], r["severity"]))
    if problems:
        log_event(request_id, "routing", "Routing incomplete: {}".format("; ".join(problems)))
    broadcast_request(request_id)
    hub.emit({"type": "new_assignment", "request_id": request_id}, users={r["driver_id"]})
    notify_offers()
    return "assigned"


def available_driver_users():
    rows = db.fetch_all("SELECT driver_id FROM ambulances WHERE status='available' AND approved=1 "
                        "AND driver_id IS NOT NULL AND lat IS NOT NULL AND lng IS NOT NULL")
    return {x["driver_id"] for x in rows}


def notify_offers(new_request_id=None):
    """Tell every online driver that the list of open requests changed."""
    users = available_driver_users()
    if users:
        hub.emit({"type": "offers_changed", "new_request_id": new_request_id}, users=users)


def driver_offers(user_id):
    """Open (pending) requests an online driver can accept, most urgent and nearest first."""
    amb = db.fetch_one("SELECT * FROM ambulances WHERE driver_id=%s", (user_id,))
    if not amb or not amb["approved"] or amb["status"] != "available" or amb["lat"] is None:
        return []
    out = []
    for r in db.fetch_all(REQUEST_SQL + " WHERE r.status='pending'"):
        out.append({
            "id": r["id"], "patient_name": r["patient_name"], "patient_age": r["patient_age"],
            "emergency_type": r["emergency_type"], "severity": r["severity"], "notes": r["notes"],
            "pickup": {"lat": r["pickup_lat"], "lng": r["pickup_lng"], "address": r["pickup_address"]},
            "hospital": {"id": r["hospital_id"], "name": r["hospital_name"]},
            "distance_m": geo.haversine(amb["lat"], amb["lng"], r["pickup_lat"], r["pickup_lng"]),
            "created_at": r["created_at"],
        })
    out.sort(key=lambda o: (SEVERITIES.index(o["severity"]), o["distance_m"]))
    return out


def accept_request(user_id, request_id):
    amb = _driver_ambulance(user_id)
    if not amb["approved"]:
        raise ServiceError("Your ambulance is waiting for administrator approval.", 403)
    if amb["status"] != "available":
        raise ServiceError("Go online first. You can only accept a request while you are available.", 409)
    result = try_dispatch(request_id, amb["id"])
    if result == "skipped":
        raise ServiceError("This request was already accepted by another ambulance or was cancelled.", 409)
    if result != "assigned":
        raise ServiceError("Could not accept the request. Please try again.", 409)


def dispatch_pending():
    if not C.AUTO_DISPATCH:
        notify_offers()
        return
    rows = db.fetch_all("SELECT id FROM requests WHERE status='pending' "
                        "ORDER BY CASE severity WHEN 'critical' THEN 1 WHEN 'serious' THEN 2 "
                        "WHEN 'moderate' THEN 3 END, created_at")
    for row in rows:
        if try_dispatch(row["id"]) == "no_ambulance":
            break


def admin_assign(request_id, ambulance_id):
    result = try_dispatch(request_id, ambulance_id)
    if result != "assigned":
        raise ServiceError("Could not assign: the request must be pending and the ambulance available "
                           "with a driver.", 409)


def cancel_request(request_id, actor):
    r = get_request(request_id)
    if not r:
        raise ServiceError("Request not found.", 404)
    allowed = ("pending", "assigned", "to_pickup") if actor["role"] == "patient" else ACTIVE + ("pending",)
    if actor["role"] == "patient" and r["patient_id"] != actor["id"]:
        raise ServiceError("Request not found.", 404)
    if r["status"] not in allowed:
        raise ServiceError("This request can no longer be cancelled.", 409)
    with db.cursor() as cur:
        cur.execute("UPDATE requests SET status='cancelled', completed_at=%s WHERE id=%s AND status=%s",
                    (utcnow(), request_id, r["status"]))
        if cur.rowcount == 0:
            raise ServiceError("This request changed just now. Please refresh.", 409)
        cur.execute("SELECT junction_id FROM junction_alerts WHERE request_id=%s AND status<>'cleared'",
                    (request_id,))
        affected = [x["junction_id"] for x in cur.fetchall()]
        cur.execute("DELETE FROM junction_alerts WHERE request_id=%s AND status<>'cleared'", (request_id,))
        if r["ambulance_id"]:
            cur.execute("UPDATE ambulances SET status='available' WHERE id=%s AND status='busy'",
                        (r["ambulance_id"],))
    log_event(request_id, "cancel", "Request #{} cancelled".format(request_id))
    notify_police(affected)
    broadcast_request(request_id)
    if r["driver_id"]:
        hub.emit({"type": "assignment_cancelled", "request_id": request_id}, users={r["driver_id"]})
    dispatch_pending()


# --------------------------------------------------------------------------- driver side

def _driver_ambulance(user_id):
    amb = db.fetch_one("SELECT * FROM ambulances WHERE driver_id=%s", (user_id,))
    if not amb:
        raise ServiceError("No ambulance is linked to your account yet. Ask the administrator.", 404)
    return amb


def _active_request_id(ambulance_id):
    row = db.fetch_one("SELECT id FROM requests WHERE ambulance_id=%s AND status IN "
                       "('assigned','to_pickup','to_hospital') ORDER BY id DESC LIMIT 1", (ambulance_id,))
    return row["id"] if row else None


def driver_state(user_id):
    amb = db.fetch_one("SELECT * FROM ambulances WHERE driver_id=%s", (user_id,))
    if not amb:
        return {"ambulance": None, "request": None}
    rid = _active_request_id(amb["id"])
    req = request_view(get_request(rid), "driver", with_routes=True) if rid else None
    return {"ambulance": amb, "request": req}


def set_availability(user_id, online):
    amb = _driver_ambulance(user_id)
    if amb["status"] == "busy":
        raise ServiceError("You are on an active trip.", 409)
    if online:
        if not amb["approved"]:
            raise ServiceError("Your ambulance is waiting for administrator approval.", 403)
        if amb["lat"] is None:
            raise ServiceError("Share your location first (allow GPS or tap the map to set it).")
        db.run("UPDATE ambulances SET status='available' WHERE id=%s", (amb["id"],))
    else:
        db.run("UPDATE ambulances SET status='offline' WHERE id=%s", (amb["id"],))
    hub.emit({"type": "fleet_changed"}, roles=("admin",))
    if online:
        dispatch_pending()


def on_location(user_id, lat, lng):
    amb = db.fetch_one("SELECT * FROM ambulances WHERE driver_id=%s", (user_id,))
    if not amb:
        return
    db.run("UPDATE ambulances SET lat=%s, lng=%s, last_seen=%s WHERE id=%s", (lat, lng, utcnow(), amb["id"]))
    hub.emit({"type": "ambulance_position", "ambulance_id": amb["id"], "reg_number": amb["reg_number"],
              "lat": lat, "lng": lng, "status": amb["status"]}, roles=("admin",))
    rid = _active_request_id(amb["id"])
    if not rid:
        return
    r = get_request(rid)
    off_route = False
    route = None
    if r["status"] in ACTIVE:
        route = get_route(r["route_hospital"] if r["status"] == "to_hospital" else r["route_pickup"])
    if route:
        prog = r["progress_m"] or 0.0
        along, off, _ = route.project(lat, lng, max(0.0, prog - 100.0), prog + 5000.0)
        if off > C.OFF_ROUTE_M:
            along, off, _ = route.project(lat, lng, max(0.0, prog - 100.0))
        if off > C.OFF_ROUTE_M:
            off_route = True
        else:
            new_prog = max(prog, along)
            if new_prog != prog:
                db.run("UPDATE requests SET progress_m=%s WHERE id=%s", (new_prog, rid))
                r["progress_m"] = new_prog
    refresh_alerts(r)
    m = metrics(r)
    base = {"type": "tracking", "request_id": rid, "status": r["status"], "metrics": m,
            "progress_m": r["progress_m"]}
    pos = dict(base, lat=lat, lng=lng, off_route=off_route)
    hub.emit(pos, users={r["patient_id"], user_id}, roles=("admin",))
    hub.emit(dict(base, lat=lat, lng=lng), hospital_id=r["hospital_id"])


def driver_action(user_id, action):
    amb = _driver_ambulance(user_id)
    rid = _active_request_id(amb["id"])
    if not rid:
        raise ServiceError("You have no active request.", 409)
    r = get_request(rid)
    now = utcnow()
    if action == "start":
        if r["status"] != "assigned":
            raise ServiceError("This trip has already started.", 409)
        _transition(rid, "assigned", "UPDATE requests SET status='to_pickup' WHERE id=%s AND status='assigned'")
        log_event(rid, "trip", "Ambulance {} is on its way to the patient".format(r["reg_number"]))
        refresh_alerts(get_request(rid))
    elif action == "pickup":
        if r["status"] != "to_pickup":
            raise ServiceError("Start the trip first.", 409)
        _require_near(amb, r["pickup_lat"], r["pickup_lng"], "the patient's pickup point")
        with db.cursor() as cur:
            cur.execute("UPDATE requests SET status='to_hospital', progress_m=0, picked_up_at=%s "
                        "WHERE id=%s AND status='to_pickup'", (now, rid))
            if cur.rowcount == 0:
                raise ServiceError("This request changed just now. Please refresh.", 409)
            cur.execute("SELECT junction_id FROM junction_alerts WHERE request_id=%s AND status<>'cleared' "
                        "AND leg='pickup'", (rid,))
            affected = [x["junction_id"] for x in cur.fetchall()]
            cur.execute("UPDATE junction_alerts SET status='cleared', cleared_at=%s "
                        "WHERE request_id=%s AND leg='pickup' AND status<>'cleared'", (now, rid))
        notify_police(affected)
        log_event(rid, "trip", "Patient picked up by {}. Heading to {}".format(r["reg_number"], r["hospital_name"]))
        problems = []
        fresh = get_request(rid)
        if not fresh["route_hospital"]:
            problems = plan_routes(rid, only_missing=True)
        if problems:
            log_event(rid, "routing", "Routing incomplete: {}".format("; ".join(problems)))
        refresh_alerts(get_request(rid))
    elif action == "complete":
        if r["status"] != "to_hospital":
            raise ServiceError("Pick up the patient first.", 409)
        _require_near(amb, r["hospital_lat"], r["hospital_lng"], r["hospital_name"])
        with db.cursor() as cur:
            cur.execute("UPDATE requests SET status='completed', hospital_status='arrived', completed_at=%s "
                        "WHERE id=%s AND status='to_hospital'", (now, rid))
            if cur.rowcount == 0:
                raise ServiceError("This request changed just now. Please refresh.", 409)
            cur.execute("SELECT junction_id FROM junction_alerts WHERE request_id=%s AND status<>'cleared'", (rid,))
            affected = [x["junction_id"] for x in cur.fetchall()]
            cur.execute("UPDATE junction_alerts SET status='cleared', cleared_at=%s "
                        "WHERE request_id=%s AND status<>'cleared'", (now, rid))
            cur.execute("UPDATE ambulances SET status='available' WHERE id=%s", (amb["id"],))
        notify_police(affected)
        log_event(rid, "hospital", "Ambulance {} arrived at {}".format(r["reg_number"], r["hospital_name"]))
        broadcast_request(rid)
        hub.emit({"type": "fleet_changed"}, roles=("admin",))
        dispatch_pending()
        return
    else:
        raise ServiceError("Unknown action.")
    broadcast_request(rid)


def _transition(rid, old, sql):
    with db.cursor() as cur:
        cur.execute(sql, (rid,))
        if cur.rowcount == 0:
            raise ServiceError("This request changed just now. Please refresh.", 409)


def _require_near(amb, lat, lng, label):
    if amb["lat"] is None:
        raise ServiceError("Your location is unknown. Allow GPS or use the simulator.")
    d = geo.haversine(amb["lat"], amb["lng"], lat, lng)
    if d > C.ARRIVAL_RADIUS_M:
        raise ServiceError("You are still {:.1f} km from {}.".format(d / 1000.0, label), 409)


def refresh_routes(user_id):
    amb = _driver_ambulance(user_id)
    rid = _active_request_id(amb["id"])
    if not rid:
        raise ServiceError("You have no active request.", 409)
    problems = plan_routes(rid, only_missing=True)
    broadcast_request(rid)
    refresh_alerts(get_request(rid))
    if problems:
        raise ServiceError("; ".join(problems), 503)


def get_alternatives(user_id):
    amb = _driver_ambulance(user_id)
    rid = _active_request_id(amb["id"])
    if not rid:
        raise ServiceError("You have no active request.", 409)
    r = get_request(rid)
    if amb["lat"] is None:
        raise ServiceError("Your location is unknown. Allow GPS or use the simulator.")
    leg = "hospital" if r["status"] == "to_hospital" else "pickup"
    target = (r["hospital_lat"], r["hospital_lng"]) if leg == "hospital" else (r["pickup_lat"], r["pickup_lng"])
    try:
        routes = routing.fetch_routes([(amb["lat"], amb["lng"]), target])
    except routing.RoutingError as exc:
        raise ServiceError(str(exc), 503)
    evaluated = routing.evaluate(routes, all_junctions())
    rec = routing.best(evaluated)["index"]
    ALT_CACHE[rid] = {"ts": time.time(), "leg": leg, "status": r["status"], "items": evaluated}
    current_cong = db.fetch_one(
        "SELECT COUNT(*) AS n FROM junction_alerts a JOIN junctions j ON j.id=a.junction_id "
        "WHERE a.request_id=%s AND a.leg=%s AND a.status<>'cleared' AND j.congested=1", (rid, leg))["n"]
    return {
        "leg": leg,
        "current": {"remaining_s": metrics(r)["leg_eta_s"], "congested": current_cong},
        "routes": [{
            "index": e["index"], "coords": e["route"]["coords"], "distance": e["route"]["distance"],
            "duration": e["route"]["duration"], "congested": e["congested"], "recommended": e["index"] == rec,
            "junctions": [{"name": h["junction"]["name"], "congested": bool(h["junction"]["congested"])}
                          for h in e["hits"]],
        } for e in evaluated],
    }


def apply_alternative(user_id, index):
    amb = _driver_ambulance(user_id)
    rid = _active_request_id(amb["id"])
    if not rid:
        raise ServiceError("You have no active request.", 409)
    entry = ALT_CACHE.get(rid)
    r = get_request(rid)
    leg = "hospital" if r["status"] == "to_hospital" else "pickup"
    if (not entry or time.time() - entry["ts"] > C.ALT_CACHE_TTL_S or entry["leg"] != leg
            or entry["status"] != r["status"]):
        raise ServiceError("Those routes have expired. Please check alternatives again.", 409)
    try:
        chosen = entry["items"][int(index)]
    except (ValueError, IndexError, TypeError):
        raise ServiceError("Unknown route.")
    ALT_CACHE.pop(rid, None)
    affected = save_leg(rid, leg, chosen["route"], chosen["hits"], reset_progress=True)
    notify_police(affected)
    fresh = get_request(rid)
    refresh_alerts(fresh)
    log_event(rid, "route", "{} switched to a new route ({:.1f} km, {} min)".format(
        r["reg_number"], chosen["route"]["distance"] / 1000.0, round(chosen["route"]["duration"] / 60.0)))
    broadcast_request(rid)
    hub.emit({"type": "route_changed", "request_id": rid}, users={r["patient_id"], user_id}, roles=("admin",))


# --------------------------------------------------------------------------- police side

def acknowledge_alert(alert_id, user):
    a = db.fetch_one(POLICE_SQL + " WHERE a.id=%s", (alert_id,))
    if not a or (user["role"] != "admin" and a["police_id"] != user["id"]):
        raise ServiceError("Alert not found.", 404)
    if a["status"] == "cleared":
        raise ServiceError("The ambulance has already crossed this junction.", 409)
    db.run("UPDATE junction_alerts SET acknowledged=1 WHERE id=%s", (alert_id,))
    r = get_request(a["request_id"])
    log_event(a["request_id"], "signal", "Signal priority (simulated) active at {} for {}".format(
        a["junction_name"], a["reg_number"]))
    notify_police([a["junction_id"]])
    if r and r["driver_id"]:
        hub.emit({"type": "signal_ack", "junction": a["junction_name"], "request_id": a["request_id"]},
                 users={r["driver_id"]})
    if r:
        broadcast_request(r["id"])


def set_congestion(junction_id, congested, note, user):
    j = db.fetch_one("SELECT * FROM junctions WHERE id=%s", (junction_id,))
    if not j or (user["role"] != "admin" and j["police_id"] != user["id"]):
        raise ServiceError("Junction not found.", 404)
    note = (note or "").strip()[:200] or None
    db.run("UPDATE junctions SET congested=%s, congestion_note=%s WHERE id=%s",
           (1 if congested else 0, note if congested else None, junction_id))
    state = "reported congested" if congested else "cleared of congestion"
    log_event(None, "traffic", "{} {}{}".format(j["name"], state, " ({})".format(note) if congested and note else ""))
    notify_police([junction_id])
    hub.emit({"type": "junction_update", "junction_id": junction_id, "congested": bool(congested)},
             roles=("admin", "police"))
    if congested:
        rows = db.fetch_all(
            "SELECT DISTINCT r.id, a2.driver_id FROM junction_alerts a JOIN requests r ON r.id=a.request_id "
            "JOIN ambulances a2 ON a2.id=r.ambulance_id "
            "WHERE a.junction_id=%s AND a.status<>'cleared' AND r.status IN ('assigned','to_pickup','to_hospital')",
            (junction_id,))
        for row in rows:
            hub.emit({"type": "route_advisory", "request_id": row["id"], "junction": j["name"],
                      "message": "Congestion reported at {}. Check alternative routes.".format(j["name"])},
                     users={row["driver_id"]})


# --------------------------------------------------------------------------- police manage their own junctions

MAX_JUNCTIONS_PER_OFFICER = 60
DUPLICATE_RADIUS_M = 30


def _junction_fields(data, current=None):
    name = " ".join(str(data.get("name", current["name"] if current else "")).split())
    if not 2 <= len(name) <= 120:
        raise ServiceError("Enter a junction name (2 to 120 characters).")
    try:
        lat = float(data.get("lat", current["lat"] if current else None))
        lng = float(data.get("lng", current["lng"] if current else None))
    except (TypeError, ValueError):
        raise ServiceError("Tap the map to choose the junction's position.")
    if lat != lat or lng != lng or not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ServiceError("That position is not valid.")
    return name, lat, lng


def _nearby_junction(lat, lng, ignore_id=None):
    for j in db.fetch_all("SELECT id, name, lat, lng, police_id FROM junctions"):
        if j["id"] != ignore_id and geo.haversine(lat, lng, j["lat"], j["lng"]) < DUPLICATE_RADIUS_M:
            return j
    return None


def junction_in_use(junction_id):
    """True while an ambulance on an active trip is still due to pass this junction."""
    return db.fetch_one(
        "SELECT a.id FROM junction_alerts a JOIN requests r ON r.id=a.request_id "
        "WHERE a.junction_id=%s AND r.status IN ('assigned','to_pickup','to_hospital') AND a.status<>'cleared' LIMIT 1",
        (junction_id,)) is not None


def unassigned_junctions():
    return db.fetch_all("SELECT id, name, lat, lng FROM junctions WHERE police_id IS NULL ORDER BY name")


def _junctions_changed():
    hub.emit({"type": "junction_update"}, roles=("admin", "police"))
    hub.emit({"type": "fleet_changed"}, roles=("admin",))


def _my_junction(user, junction_id):
    j = db.fetch_one("SELECT * FROM junctions WHERE id=%s AND police_id=%s", (junction_id, user["id"]))
    if not j:
        raise ServiceError("Junction not found.", 404)
    return j


def sync_junction_to_active_routes(junction_id):
    """A junction was added or moved: add it to ambulances that are already on their way, if it lies ahead of them."""
    j = db.fetch_one("SELECT id, name, lat, lng, police_id, congested FROM junctions WHERE id=%s", (junction_id,))
    if not j:
        return 0
    added, touched = 0, []
    for r in db.fetch_all(REQUEST_SQL + " WHERE r.status IN ('assigned','to_pickup','to_hospital')"):
        for leg, raw in (("pickup", r["route_pickup"]), ("hospital", r["route_hospital"])):
            if not raw or (r["status"] == "to_hospital" and leg == "pickup"):
                continue
            hits = geo.junctions_on_route(get_route(raw), [j], C.JUNCTION_RADIUS_M)
            if not hits:
                continue
            current_leg = leg == ("hospital" if r["status"] == "to_hospital" else "pickup")
            if current_leg and hits[0]["along_m"] < (r["progress_m"] or 0.0) - C.JUNCTION_PASS_M:
                continue                                  # the ambulance has already gone past this spot
            if db.fetch_one("SELECT id FROM junction_alerts WHERE request_id=%s AND junction_id=%s AND leg=%s",
                            (r["id"], junction_id, leg)):
                continue
            db.run("INSERT INTO junction_alerts (request_id, junction_id, leg, along_m, direction) VALUES (%s,%s,%s,%s,%s)",
                   (r["id"], junction_id, leg, hits[0]["along_m"], hits[0]["direction"]))
            log_event(r["id"], "junction", "{} added to the route of ambulance {}".format(j["name"], r["reg_number"]))
            added += 1
            touched.append(r["id"])
    if added:
        for rid in set(touched):
            refresh_alerts(get_request(rid))              # may alert the officer straight away
        notify_police([junction_id])
    return added


def police_add_junction(user, data):
    name, lat, lng = _junction_fields(data)
    if db.fetch_one("SELECT COUNT(*) AS n FROM junctions WHERE police_id=%s", (user["id"],))["n"] >= MAX_JUNCTIONS_PER_OFFICER:
        raise ServiceError("You can manage up to {} junctions.".format(MAX_JUNCTIONS_PER_OFFICER), 409)
    dup = _nearby_junction(lat, lng)
    if dup:
        raise ServiceError("A junction called \"{}\" already exists within {} m of this spot{}.".format(
            dup["name"], DUPLICATE_RADIUS_M, " and is free to pick up below" if dup["police_id"] is None else ""), 409)
    jid = db.run("INSERT INTO junctions (name, lat, lng, police_id) VALUES (%s,%s,%s,%s)", (name, lat, lng, user["id"]))
    log_event(None, "traffic", "{} added the junction {}".format(user["name"], name))
    sync_junction_to_active_routes(jid)
    _junctions_changed()
    return jid


def police_claim_junction(user, junction_id):
    j = db.fetch_one("SELECT * FROM junctions WHERE id=%s", (junction_id,))
    if not j:
        raise ServiceError("Junction not found.", 404)
    if db.fetch_one("SELECT COUNT(*) AS n FROM junctions WHERE police_id=%s", (user["id"],))["n"] >= MAX_JUNCTIONS_PER_OFFICER:
        raise ServiceError("You can manage up to {} junctions.".format(MAX_JUNCTIONS_PER_OFFICER), 409)
    with db.cursor() as cur:
        cur.execute("UPDATE junctions SET police_id=%s WHERE id=%s AND police_id IS NULL", (user["id"], junction_id))
        if cur.rowcount == 0:
            raise ServiceError("This junction is no longer available: another officer has picked it up.", 409)
    log_event(None, "traffic", "{} picked up the junction {}".format(user["name"], j["name"]))
    notify_police([junction_id])                           # ambulances already routed here now alert the new officer
    _junctions_changed()


def police_update_junction(user, junction_id, data):
    j = _my_junction(user, junction_id)
    name, lat, lng = _junction_fields(data, j)
    moved = geo.haversine(lat, lng, j["lat"], j["lng"]) > 1.0
    if moved:
        if junction_in_use(junction_id):
            raise ServiceError("An ambulance is currently routed through this junction, so it cannot be moved right now. "
                               "You can still rename it.", 409)
        dup = _nearby_junction(lat, lng, ignore_id=junction_id)
        if dup:
            raise ServiceError("A junction called \"{}\" already exists within {} m of that spot.".format(
                dup["name"], DUPLICATE_RADIUS_M), 409)
    db.run("UPDATE junctions SET name=%s, lat=%s, lng=%s WHERE id=%s", (name, lat, lng, junction_id))
    log_event(None, "traffic", "{} updated the junction {}".format(user["name"], name))
    if moved:
        sync_junction_to_active_routes(junction_id)
    _junctions_changed()


def police_release_junction(user, junction_id):
    j = _my_junction(user, junction_id)
    if junction_in_use(junction_id):
        raise ServiceError("An ambulance is currently routed through this junction. Release it once the ambulance has passed.", 409)
    db.run("UPDATE junctions SET police_id=NULL WHERE id=%s", (junction_id,))
    log_event(None, "traffic", "{} released the junction {}".format(user["name"], j["name"]))
    _junctions_changed()
