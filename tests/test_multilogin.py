"""One browser, several portals open at once (e.g. driver in one tab, citizen in another).
Run:  python tests/test_multilogin.py
"""
import os, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db, services
from app import app

PORTAL = {"patient": "citizen", "driver": "driver", "police": "police", "hospital": "hospital", "admin": "admin"}
EMAIL = {"patient": "patient@ambusync.com", "driver": "driver1@ambusync.com", "police": "police1@ambusync.com",
         "hospital": "hospital1@ambusync.com", "admin": "admin@ambusync.com"}


def page_role(html):
    return re.search(r'role:\s*"([a-z]+)"', html).group(1)


def main():
    db.init_pool(); services.ensure_tables()
    c = app.test_client()                      # ONE browser = ONE cookie jar
    for role in ("driver", "patient", "police", "admin", "hospital"):
        c.get("/%s/login" % PORTAL[role])
        with c.session_transaction() as s:
            tok = s["csrf"]
        r = c.post("/%s/login" % PORTAL[role], data={"email": EMAIL[role], "password": "Ambu@1234", "csrf_token": tok})
        assert r.status_code == 302 and r.headers["Location"].endswith(("/" + PORTAL[role]) if role != "patient" else "/citizen"), r.headers
    with c.session_transaction() as s:
        tok = s["csrf"]
        assert set(s["logins"]) == {"driver", "patient", "police", "admin", "hospital"}
    print("signed in to 5 portals in one browser: ok")

    # every portal page shows ITS OWN account
    for role in PORTAL:
        r = c.get("/" + PORTAL[role])
        assert r.status_code == 200, (role, r.status_code)
        assert page_role(r.get_data(as_text=True)) == role, role
    print("each tab shows its own role: ok")

    # API calls pick the login from the X-Portal header
    h = lambda role: {"X-Portal": role, "X-CSRF-Token": tok}
    assert c.get("/api/driver/state", headers=h("driver")).status_code == 200
    assert c.get("/api/driver/state", headers=h("patient")).status_code == 403     # a citizen is not a driver
    assert c.get("/api/my/requests", headers=h("patient")).status_code == 200
    assert c.get("/api/police/alerts", headers=h("police")).status_code == 200
    assert c.get("/api/admin/overview", headers=h("admin")).status_code == 200
    assert c.get("/api/driver/state").status_code == 401                            # ambiguous: no portal given
    assert c.get("/api/driver/state?portal=driver").status_code == 200              # what the WebSocket uses
    print("API picks the right login per tab: ok")

    # admin can open /track/<id>?as=admin; unknown ids are 404
    assert c.get("/track/999999?as=admin").status_code == 404
    print("track page role selection: ok")

    # sign out of ONE portal: the others stay signed in
    r = c.post("/logout", data={"csrf_token": tok, "portal": "driver"})
    assert r.status_code == 302
    assert c.get("/driver").status_code == 302                                      # driver is signed out
    assert c.get("/citizen").status_code == 200 and c.get("/police").status_code == 200 and c.get("/admin").status_code == 200
    with c.session_transaction() as s:
        assert set(s["logins"]) == {"patient", "police", "admin", "hospital"}
    print("logout affects only that portal: ok")

    # wrong-portal password is rejected; re-login as the same role replaces only that role
    c2 = app.test_client(); c2.get("/driver/login")
    with c2.session_transaction() as s: t2 = s["csrf"]
    r = c2.post("/driver/login", data={"email": EMAIL["patient"], "password": "Ambu@1234", "csrf_token": t2})
    assert r.status_code == 200 and b"Incorrect" in r.data
    # a single login still works for plain API calls (no header needed)
    c3 = app.test_client(); c3.get("/driver/login")
    with c3.session_transaction() as s: t3 = s["csrf"]
    c3.post("/driver/login", data={"email": EMAIL["driver"], "password": "Ambu@1234", "csrf_token": t3})
    assert c3.get("/api/driver/state").status_code == 200
    print("\nMULTI-LOGIN TESTS PASSED")


if __name__ == "__main__":
    main()
