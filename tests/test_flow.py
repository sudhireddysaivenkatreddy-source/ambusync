"""End-to-end logic test with a fake routing service (no internet needed).

Run:  python tests/test_flow.py     (needs the demo data from seed.py)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db
import geo
import routing
import services
from app import app


def line(a, b, n=80, bulge=0.0):
    pts = []
    for i in range(n + 1):
        t = i / n
        off = bulge * (1 - abs(2 * t - 1))
        pts.append([round(a[0] + (b[0] - a[0]) * t + off, 5), round(a[1] + (b[1] - a[1]) * t, 5)])
    length = sum(geo.haversine(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) for i in range(n))
    return {"coords": pts, "distance": length, "duration": length / 11.0}


def fake_fetch(points, alternatives=True):
    a, b = points
    return [line(a, b), line(a, b, bulge=0.004)]


routing.fetch_routes = fake_fetch


def login(email):
    portal = {"patient": "citizen", "driver": "driver", "police": "police", "hospital": "hospital", "admin": "admin"}[
        "patient" if email.startswith("patient") else "driver" if email.startswith("driver") else
        "police" if email.startswith("police") else "hospital" if email.startswith("hospital") else "admin"]
    c = app.test_client()
    c.get("/%s/login" % portal)
    with c.session_transaction() as s:
        tok = s["csrf"]
    r = c.post("/%s/login" % portal, data={"email": email, "password": "Ambu@1234", "csrf_token": tok})
    assert r.status_code == 302, r.data
    with c.session_transaction() as s:
        c.tok = s["csrf"]
    return c


def post(c, url, data=None):
    return c.post(url, json=data or {}, headers={"X-CSRF-Token": c.tok})


def reset():
    for t in ("junction_alerts", "events", "requests"):
        db.run("DELETE FROM {}".format(t))
    db.run("DELETE FROM junctions WHERE name LIKE 'TEST %'")
    db.run("UPDATE junctions SET congested=0, congestion_note=NULL")
    db.run("UPDATE ambulances SET status='offline'")
    for reg, lat, lng in (("TS09 UA 1101", 17.4065, 78.4691), ("TS09 UB 2202", 17.4399, 78.4983), ("TS10 UC 3303", 17.3950, 78.4400)):
        db.run("UPDATE ambulances SET lat=%s, lng=%s WHERE reg_number=%s", (lat, lng, reg))


def drive(route, driver_id, upto_m):
    d = 0.0
    while d <= upto_m:
        lat, lng = route.point_at(d)
        services.on_location(driver_id, lat, lng)
        d += 120.0


def main():
    from config import Config
    Config.AUTO_DISPATCH = True      # this test covers the automatic-assignment mode
    db.init_pool()
    services.ensure_tables()
    reset()
    patient, driver, police1, admin = (login("patient@ambusync.com"), login("driver1@ambusync.com"),
                                       login("police1@ambusync.com"), login("admin@ambusync.com"))
    did = db.fetch_one("SELECT id FROM users WHERE email='driver1@ambusync.com'")["id"]

    # security basics
    assert app.test_client().get("/api/driver/state").status_code == 401
    assert patient.get("/api/driver/state").status_code == 403
    assert patient.post("/api/requests", json={}).status_code == 400            # missing CSRF
    assert post(patient, "/api/requests", {}).status_code == 400               # validation

    # two temporary junctions on the straight pickup->hospital line (so the hospital leg has junctions)
    p1 = db.fetch_one("SELECT id FROM users WHERE email='police1@ambusync.com'")["id"]
    a, b = (17.4375, 78.4483), (17.4261, 78.4977)
    for k, f in enumerate((0.4, 0.7)):
        db.run("INSERT INTO junctions (name, lat, lng, police_id) VALUES (%s,%s,%s,%s)",
               ("TEST %d" % k, a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, p1))

    # no ambulance online -> pending
    body = {"patient_name": "Test Patient", "patient_age": 54, "contact_phone": "9876543210",
            "emergency_type": "Cardiac emergency", "severity": "critical", "pickup_lat": 17.4375,
            "pickup_lng": 78.4483, "pickup_address": "Ameerpet", "hospital_id": 3}
    r = post(patient, "/api/requests", body)
    assert r.status_code == 201, r.data
    rid = r.json["id"]
    assert r.json["request"]["status"] == "pending"
    assert post(patient, "/api/requests", body).status_code == 409             # one active request only
    print("pending ok")

    # driver goes online -> auto dispatch of pending request
    st = post(driver, "/api/driver/availability", {"online": True})
    assert st.status_code == 200, st.data
    req = st.json["request"]
    assert req and req["id"] == rid and req["status"] == "assigned", req
    assert req["routes"]["pickup"] and req["routes"]["hospital"]
    print("auto-dispatch ok; hospital notified status:", req["hospital_status"])

    alerts = db.fetch_all("SELECT a.leg, a.status, j.name, ROUND(a.along_m) m FROM junction_alerts a JOIN junctions j ON j.id=a.junction_id WHERE request_id=%s ORDER BY leg, along_m", (rid,))
    print("junction alerts:", [(a["leg"], a["name"], a["m"], a["status"]) for a in alerts])
    assert alerts, "route should pass at least one junction"

    # cannot pick up before starting / too far
    assert post(driver, "/api/driver/action", {"action": "pickup"}).status_code == 409
    assert post(driver, "/api/driver/action", {"action": "start"}).status_code == 200
    assert post(driver, "/api/driver/action", {"action": "pickup"}).status_code == 409   # far away
    print("state guards ok")

    # drive towards pickup; watch alerts progress
    r1 = geo.Route.from_dict(req["routes"]["pickup"])
    seen = set()
    d = 0.0
    while d < r1.length:
        lat, lng = r1.point_at(d)
        services.on_location(did, lat, lng)
        for a in db.fetch_all("SELECT status FROM junction_alerts WHERE request_id=%s AND leg='pickup'", (rid,)):
            seen.add(a["status"])
        d += 100.0
    lat, lng = r1.point_at(r1.length)
    services.on_location(did, lat, lng)
    print("pickup leg statuses seen:", sorted(seen))
    assert "approaching" in seen
    rest = db.fetch_all("SELECT along_m FROM junction_alerts WHERE request_id=%s AND leg='pickup' AND status<>'cleared'", (rid,))
    # a junction sitting exactly at the pickup point is not 'crossed' yet; everything earlier must be
    assert all(abs(x["along_m"] - r1.length) < 30 for x in rest), rest

    # police view
    pa = police1.get("/api/police/alerts").json
    print("police1 alerts:", [(a["junction_name"], a["status"]) for a in pa["alerts"]])

    # congestion + alternatives while on the hospital leg
    assert post(driver, "/api/driver/action", {"action": "pickup"}).status_code == 200
    assert db.fetch_one("SELECT COUNT(*) n FROM junction_alerts WHERE request_id=%s AND leg='pickup' AND status<>'cleared'", (rid,))["n"] == 0
    m = services.metrics(services.get_request(rid))
    assert m["leg"] == "hospital" and m["eta_hospital_s"] > 0
    hosp_alerts = db.fetch_all("SELECT j.id, j.name, a.status FROM junction_alerts a JOIN junctions j ON j.id=a.junction_id WHERE a.request_id=%s AND a.leg='hospital' ORDER BY a.along_m", (rid,))
    print("hospital leg junctions:", [(a["name"], a["status"]) for a in hosp_alerts])
    if hosp_alerts:
        target = hosp_alerts[-1]
        owner = db.fetch_one("SELECT u.email FROM junctions j JOIN users u ON u.id=j.police_id WHERE j.id=%s", (target["id"],))["email"]
        pc = login(owner)
        assert post(pc, "/api/junctions/%d/congestion" % target["id"], {"congested": True, "note": "Procession"}).status_code == 200
        alt = driver.get("/api/driver/alternatives")
        assert alt.status_code == 200, alt.data
        print("alternatives:", [(x["index"], round(x["duration"]), x["congested"], x["recommended"]) for x in alt.json["routes"]])
        pick = [x for x in alt.json["routes"] if x["recommended"]][0]["index"]
        assert post(driver, "/api/driver/route", {"index": pick}).status_code == 200
        assert post(driver, "/api/driver/route", {"index": pick}).status_code == 409        # cache consumed
        print("reroute ok")

    # complete trip: must be near hospital
    assert post(driver, "/api/driver/action", {"action": "complete"}).status_code == 409
    st = driver.get("/api/driver/state").json["request"]
    r2 = geo.Route.from_dict(st["routes"]["hospital"])
    d = 0.0
    while d < r2.length:
        lat, lng = r2.point_at(d)
        services.on_location(did, lat, lng)
        d += 150.0
    lat, lng = r2.point_at(r2.length)
    services.on_location(did, lat, lng)
    res = post(driver, "/api/driver/action", {"action": "complete"})
    assert res.status_code == 200, res.data
    fin = services.get_request(rid)
    assert fin["status"] == "completed" and fin["hospital_status"] == "arrived"
    amb = db.fetch_one("SELECT status FROM ambulances WHERE driver_id=%s", (did,))
    assert amb["status"] == "available"
    left = db.fetch_one("SELECT COUNT(*) n FROM junction_alerts WHERE request_id=%s AND status<>'cleared'", (rid,))["n"]
    assert left == 0
    print("trip completed ok")

    # cancel flow
    r = post(patient, "/api/requests", body)
    assert r.status_code == 201
    rid2 = r.json["id"]
    assert services.get_request(rid2)["status"] == "assigned"
    assert post(patient, "/api/requests/%d/cancel" % rid2).status_code == 200
    assert services.get_request(rid2)["status"] == "cancelled"
    assert db.fetch_one("SELECT status FROM ambulances WHERE driver_id=%s", (did,))["status"] == "available"
    print("cancel ok")

    ov = admin.get("/api/admin/overview")
    assert ov.status_code == 200 and ov.json["events"]
    print("admin overview ok; events:", len(ov.json["events"]))
    reset()
    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()
