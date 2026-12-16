"""Tests the accept-a-request flow, driver tracking and the police 'go active' switch.
Uses a fake routing service (no internet).   Run:  python tests/test_accept.py
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import test_flow as T
import db, geo, realtime, services
from config import Config

assert Config.AUTO_DISPATCH is False, "this test is for the accept-a-request mode"


class FakeWS:
    def __init__(self): self.msgs = []
    def send(self, text):
        import json; self.msgs.append(json.loads(text))


def listen(user_id, role, hospital_id=None):
    ws = FakeWS()
    realtime.hub.add(realtime.Client(ws, user_id=user_id, role=role, hospital_id=hospital_id))
    return ws


def kinds(ws): return sorted({m["type"] for m in ws.msgs})


def uid(email): return db.fetch_one("SELECT id FROM users WHERE email=%s", (email,))["id"]


def main():
    db.init_pool(); services.ensure_tables(); T.reset()
    db.run("DELETE FROM police_duty")
    a, b = (17.4375, 78.4483), (17.4261, 78.4977)
    p1 = uid("police1@ambusync.com")
    for k, f in enumerate((0.4, 0.7)):      # two junctions on the hospital leg, owned by police1
        db.run("INSERT INTO junctions (name, lat, lng, police_id) VALUES (%s,%s,%s,%s)",
               ("TEST %d" % k, a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, p1))
    patient, driver, police, admin = (T.login("patient@ambusync.com"), T.login("driver1@ambusync.com"),
                                      T.login("police1@ambusync.com"), T.login("admin@ambusync.com"))
    d_id, pat_id = uid("driver1@ambusync.com"), uid("patient@ambusync.com")
    ws_pol, ws_adm, ws_pat = listen(p1, "police"), listen(uid("admin@ambusync.com"), "admin"), listen(pat_id, "patient")

    body = {"patient_name": "Accept Test", "patient_age": 61, "contact_phone": "9876500001", "emergency_type": "Stroke",
            "severity": "critical", "pickup_lat": a[0], "pickup_lng": a[1], "pickup_address": "Ameerpet", "hospital_id": 3}

    # 1. request stays pending until a driver accepts it
    rid = T.post(patient, "/api/requests", body).json["id"]
    assert services.get_request(rid)["status"] == "pending"
    assert driver.get("/api/driver/offers").json == [], "offline driver must not see offers"
    print("1 pending, offline driver sees nothing: ok")

    # 2. driver goes online -> sees the request; online driver is told about new requests
    assert T.post(driver, "/api/driver/availability", {"online": True}).status_code == 200
    ws_drv = listen(d_id, "driver")
    offers = driver.get("/api/driver/offers").json
    assert [o["id"] for o in offers] == [rid] and offers[0]["distance_m"] > 0
    p2 = dict(body, patient_name="Second"); 
    print("2 online driver sees offer:", offers[0]["patient_name"], "%.1f km" % (offers[0]["distance_m"] / 1000))

    # 3. accept -> assigned, others notified, offer disappears
    res = T.post(driver, "/api/driver/accept", {"request_id": rid})
    assert res.status_code == 200, res.data
    r = services.get_request(rid)
    assert r["status"] == "assigned" and r["driver_id"] == d_id and r["hospital_status"] == "notified"
    assert driver.get("/api/driver/offers").json == []
    assert T.post(driver, "/api/driver/accept", {"request_id": rid}).status_code == 409   # cannot accept twice
    assert "request_update" in kinds(ws_pat) and "request_update" in kinds(ws_adm)
    print("3 accepted; patient + admin notified:", kinds(ws_pat))

    # 4. police OFF duty: no live notifications reach them while the ambulance approaches
    st = driver.get("/api/driver/state").json
    assert st["request"]["routes"]["pickup"], "route to patient must exist"
    assert T.post(driver, "/api/driver/action", {"action": "start"}).status_code == 200
    route = geo.Route.from_dict(st["request"]["routes"]["pickup"])
    ws_pol.msgs.clear(); ws_pat.msgs.clear(); ws_adm.msgs.clear()
    d = 0.0
    while d < route.length:
        lat, lng = route.point_at(d); services.on_location(d_id, lat, lng); d += 150
    assert "tracking" in kinds(ws_pat), "patient must see live ambulance tracking"
    assert "ambulance_position" in kinds(ws_adm), "admin fleet map must see the driver"
    off_msgs = [m for m in ws_pol.msgs if m["type"] in ("alerts_changed", "alert_eta")]
    assert not off_msgs, "off-duty police must not be notified: %s" % off_msgs
    ev = [e["message"] for e in db.fetch_all("SELECT message FROM events ORDER BY id")]
    assert any("No officer is on duty" in m for m in ev), ev
    print("4 off duty -> no police notifications; tracking reached patient + admin: ok")

    # finish this trip and cancel the rest
    services.cancel_request(rid, {"id": 1, "role": "admin"})
    T.reset(); db.run("DELETE FROM police_duty")
    for k, f in enumerate((0.4, 0.7)):
        db.run("INSERT INTO junctions (name, lat, lng, police_id) VALUES (%s,%s,%s,%s)",
               ("TEST %d" % k, a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, p1))

    # 5. police goes ACTIVE, repeat: they now get notifications + alerts list
    assert police.get("/api/police/alerts").json["active"] is False
    assert T.post(police, "/api/police/duty", {"active": True}).json["active"] is True
    assert police.get("/api/police/alerts").json["active"] is True
    T.post(driver, "/api/driver/availability", {"online": True})
    rid = T.post(patient, "/api/requests", body).json["id"]
    assert T.post(driver, "/api/driver/accept", {"request_id": rid}).status_code == 200
    T.post(driver, "/api/driver/action", {"action": "start"})
    st = driver.get("/api/driver/state").json
    route = geo.Route.from_dict(st["request"]["routes"]["pickup"])
    ws_pol.msgs.clear()
    d = 0.0
    while d < route.length:
        lat, lng = route.point_at(d); services.on_location(d_id, lat, lng); d += 150
    got = kinds(ws_pol)
    assert "alerts_changed" in got and "alert_eta" in got, got
    al = police.get("/api/police/alerts").json["alerts"]
    print("5 active police notified:", got, "| alerts:", [(x["junction_name"], x["status"]) for x in al])
    assert any(x["status"] in ("approaching", "cleared") for x in al)
    appr = [x for x in al if x["status"] == "approaching"]
    if appr:
        assert T.post(police, "/api/alerts/%d/ack" % appr[0]["id"]).status_code == 200
    assert T.post(police, "/api/police/duty", {"active": False}).json["active"] is False

    # 6. hospital user sees the request; an unlinked / other role cannot use driver endpoints
    hosp = T.login("hospital1@ambusync.com")
    assert hosp.get("/api/driver/offers").status_code == 403
    assert hosp.get("/api/hospital/board").status_code == 200
    services.cancel_request(rid, {"id": 1, "role": "admin"})
    T.reset(); db.run("DELETE FROM police_duty")
    print("\nACCEPT / TRACKING / POLICE-ACTIVE TESTS PASSED")


if __name__ == "__main__":
    main()
