"""Police add / pick up / edit / release junctions, and new junctions reach ambulances already en route.
Run:  python tests/test_junctions.py
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import test_flow as T
from test_accept import listen, kinds, uid
import db, geo, services


def main():
    db.init_pool(); services.ensure_tables(); T.reset(); db.run("DELETE FROM police_duty")
    db.run("DELETE FROM junctions WHERE name LIKE 'PT %'")
    p1, p2 = uid("police1@ambusync.com"), uid("police2@ambusync.com")
    police1, police2, patient, driver = (T.login("police1@ambusync.com"), T.login("police2@ambusync.com"),
                                         T.login("patient@ambusync.com"), T.login("driver1@ambusync.com"))
    ws1 = listen(p1, "police")

    # 1. add a junction (far from every seeded one)
    r = T.post(police1, "/api/police/junctions", {"name": "PT Alpha", "lat": 17.5100, "lng": 78.3300})
    assert r.status_code == 201, r.data
    alpha = r.json["id"]
    mine = police1.get("/api/police/alerts").json
    assert any(j["id"] == alpha for j in mine["junctions"])
    assert T.post(police1, "/api/police/junctions", {"name": "PT Dup", "lat": 17.51005, "lng": 78.33005}).status_code == 409
    assert T.post(police1, "/api/police/junctions", {"name": "x", "lat": 17.5, "lng": 78.3}).status_code == 400
    assert T.post(police1, "/api/police/junctions", {"name": "PT Bad", "lat": 999, "lng": 78.3}).status_code == 400
    assert T.post(police1, "/api/police/junctions", {"name": "PT NoPos"}).status_code == 400
    print("1 add + duplicate/validation guards: ok")

    # 2. pick up an unassigned junction; only one officer can win
    free = db.run("INSERT INTO junctions (name, lat, lng) VALUES ('PT Free', 17.5200, 78.3400)")
    assert any(j["id"] == free for j in police1.get("/api/police/alerts").json["unassigned"])
    assert T.post(police1, "/api/police/junctions/%d/claim" % free).status_code == 200
    assert T.post(police2, "/api/police/junctions/%d/claim" % free).status_code == 409
    assert not any(j["id"] == free for j in police2.get("/api/police/alerts").json["unassigned"])
    assert T.post(police2, "/api/police/junctions/%d/claim" % 999999).status_code == 404
    print("2 pick up + race: ok")

    # 3. rename / move / permissions
    assert T.post(police2, "/api/police/junctions/%d/release" % alpha).status_code == 404   # not theirs
    assert police2.patch("/api/police/junctions/%d" % alpha, json={"name": "hack"}, headers={"X-CSRF-Token": police2.tok}).status_code == 404
    res = police1.patch("/api/police/junctions/%d" % alpha, json={"name": "PT Alpha Renamed", "lat": 17.5110, "lng": 78.3310},
                        headers={"X-CSRF-Token": police1.tok})
    assert res.status_code == 200, res.data
    j = db.fetch_one("SELECT * FROM junctions WHERE id=%s", (alpha,))
    assert j["name"] == "PT Alpha Renamed" and abs(j["lat"] - 17.5110) < 1e-9
    print("3 rename + move + ownership: ok")

    # 4. new junction reaches an ambulance that is already on its way
    a, b = (17.4375, 78.4483), (17.4261, 78.4977)
    T.post(police1, "/api/police/duty", {"active": True})
    T.post(driver, "/api/driver/availability", {"online": True})
    body = {"patient_name": "Junction Test", "patient_age": 50, "contact_phone": "9876500002", "emergency_type": "Stroke",
            "severity": "critical", "pickup_lat": a[0], "pickup_lng": a[1], "hospital_id": 3}
    rid = T.post(patient, "/api/requests", body).json["id"]
    assert T.post(driver, "/api/driver/accept", {"request_id": rid}).status_code == 200
    T.post(driver, "/api/driver/action", {"action": "start"})
    st = driver.get("/api/driver/state").json["request"]
    pick = geo.Route.from_dict(st["routes"]["pickup"])
    hosp = geo.Route.from_dict(st["routes"]["hospital"])
    ws1.msgs.clear()
    ahead = pick.point_at(pick.length * 0.30)
    new = T.post(police1, "/api/police/junctions", {"name": "PT Ahead", "lat": ahead[0], "lng": ahead[1]})
    assert new.status_code == 201, new.data
    al = {x["junction_name"]: x for x in police1.get("/api/police/alerts").json["alerts"]}
    assert "PT Ahead" in al and al["PT Ahead"]["status"] == "approaching", al.get("PT Ahead")
    assert "alerts_changed" in kinds(ws1), kinds(ws1)
    print("4a junction added ahead of a moving ambulance -> approaching alert + notification: ok")
    later = hosp.point_at(hosp.length * 0.55)
    assert T.post(police1, "/api/police/junctions", {"name": "PT Later", "lat": later[0], "lng": later[1]}).status_code == 201
    al = {x["junction_name"]: x for x in police1.get("/api/police/alerts").json["alerts"]}
    assert al["PT Later"]["status"] == "scheduled" and al["PT Later"]["leg"] == "hospital"
    print("4b junction on the later (hospital) leg -> scheduled: ok")

    # drive past 60% of the pickup leg, then add a junction behind the ambulance: must NOT be added
    d = 0.0
    while d < pick.length * 0.6:
        lat, lng = pick.point_at(d); services.on_location(uid("driver1@ambusync.com"), lat, lng); d += 120
    behind = pick.point_at(pick.length * 0.15)
    assert T.post(police1, "/api/police/junctions", {"name": "PT Behind", "lat": behind[0], "lng": behind[1]}).status_code == 201
    names = [x["junction_name"] for x in police1.get("/api/police/alerts").json["alerts"]]
    assert "PT Behind" not in names, names
    print("4c junction already passed -> no alert: ok")

    # 5. in-use protection
    later_id = db.fetch_one("SELECT id FROM junctions WHERE name='PT Later'")["id"]
    far = police1.patch("/api/police/junctions/%d" % later_id, json={"lat": 17.40, "lng": 78.40}, headers={"X-CSRF-Token": police1.tok})
    assert far.status_code == 409, far.data
    ren = police1.patch("/api/police/junctions/%d" % later_id, json={"name": "PT Later 2"}, headers={"X-CSRF-Token": police1.tok})
    assert ren.status_code == 200
    assert T.post(police1, "/api/police/junctions/%d/release" % later_id).status_code == 409
    print("5 move/release blocked while an ambulance is due; rename still allowed: ok")

    # 6. after the trip ends the junction can be released and picked up again by someone else
    services.cancel_request(rid, {"id": 1, "role": "admin"})
    assert T.post(police1, "/api/police/junctions/%d/release" % later_id).status_code == 200
    assert T.post(police2, "/api/police/junctions/%d/claim" % later_id).status_code == 200
    print("6 release + re-claim after the trip: ok")

    db.run("DELETE FROM junctions WHERE name LIKE 'PT %'")
    T.reset(); db.run("DELETE FROM police_duty")
    print("\nJUNCTION MANAGEMENT TESTS PASSED")


if __name__ == "__main__":
    main()
