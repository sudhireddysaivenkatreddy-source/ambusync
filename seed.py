"""Create the AmbuSync database tables and (optionally) load demo data.

Run once:   python seed.py
"""
import sys
from datetime import datetime, timezone

import mysql.connector
from werkzeug.security import generate_password_hash

from config import Config

DEMO_PASSWORD = "Ambu@1234"


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def create_schema():
    conn = mysql.connector.connect(host=Config.DB_HOST, port=Config.DB_PORT, user=Config.DB_USER,
                                   password=Config.DB_PASSWORD)
    cur = conn.cursor()
    with open("schema.sql", encoding="utf-8") as f:
        text = f.read()
    if "--reset" in sys.argv:
        cur.execute("DROP DATABASE IF EXISTS `{}`".format(Config.DB_NAME))
        print("Old database removed.")
    cur.execute("CREATE DATABASE IF NOT EXISTS `{}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci".format(Config.DB_NAME))
    cur.execute("USE `{}`".format(Config.DB_NAME))
    for stmt in [s.strip() for s in text.split(";") if s.strip()]:
        if stmt.upper().startswith(("CREATE DATABASE", "USE ")):
            continue
        cur.execute(stmt)
    conn.commit()
    return conn, cur


def seed(conn, cur):
    cur.execute("SELECT COUNT(*) FROM users")
    if cur.fetchone()[0]:
        print("Users already exist - demo data skipped.")
        return
    pw = generate_password_hash(DEMO_PASSWORD)

    def user(name, email, phone, role):
        cur.execute("INSERT INTO users (name,email,phone,password_hash,role,created_at) VALUES (%s,%s,%s,%s,%s,%s)",
                    (name, email, phone, pw, role, now()))
        return cur.lastrowid

    user("System Admin", "admin@ambusync.com", "9000000001", "admin")
    user("Demo Citizen", "patient@ambusync.com", "9000000002", "patient")
    drivers = [user("Ravi Kumar", "driver1@ambusync.com", "9000000011", "driver"),
               user("Suresh Babu", "driver2@ambusync.com", "9000000012", "driver"),
               user("Imran Khan", "driver3@ambusync.com", "9000000013", "driver")]
    police = [user("SI Anitha Rao", "police1@ambusync.com", "9000000021", "police"),
              user("SI Venkat Reddy", "police2@ambusync.com", "9000000022", "police"),
              user("SI Farhan Ali", "police3@ambusync.com", "9000000023", "police")]
    hosp_users = [user("NIMS Emergency Desk", "hospital1@ambusync.com", "9000000031", "hospital"),
                  user("KIMS Emergency Desk", "hospital2@ambusync.com", "9000000032", "hospital")]

    # Approximate Hyderabad coordinates for demonstration. Fine-tune junctions in Admin > Junctions.
    hospitals = [
        ("Nizam's Institute of Medical Sciences (NIMS)", "Punjagutta, Hyderabad", 17.4239, 78.4509, "04023489000"),
        ("Osmania General Hospital", "Afzalgunj, Hyderabad", 17.3716, 78.4748, "04024600146"),
        ("Gandhi Hospital", "Musheerabad, Secunderabad", 17.4261, 78.4977, "04027505566"),
        ("Yashoda Hospital Somajiguda", "Somajiguda, Hyderabad", 17.4262, 78.4570, "04045674567"),
        ("Apollo Hospital Jubilee Hills", "Jubilee Hills, Hyderabad", 17.4170, 78.4118, "04023607777"),
        ("KIMS Hospital Secunderabad", "Minister Road, Secunderabad", 17.4417, 78.4876, "04044885000"),
    ]
    links = {0: hosp_users[0], 5: hosp_users[1]}      # NIMS and KIMS have portal accounts
    for i, h in enumerate(hospitals):
        cur.execute("INSERT INTO hospitals (name,address,lat,lng,phone,user_id) VALUES (%s,%s,%s,%s,%s,%s)",
                    h + (links.get(i),))

    ambulances = [("TS09 UA 1101", "ALS", drivers[0], 17.4065, 78.4691),
                  ("TS09 UB 2202", "BLS", drivers[1], 17.4399, 78.4983),
                  ("TS10 UC 3303", "ICU", drivers[2], 17.3950, 78.4400)]
    for reg, typ, drv, lat, lng in ambulances:
        cur.execute("INSERT INTO ambulances (reg_number,type,status,lat,lng,driver_id,approved) VALUES (%s,%s,'offline',%s,%s,%s,1)",
                    (reg, typ, lat, lng, drv))

    junctions = [
        ("Begumpet Flyover Junction", 17.4440, 78.4650, 0), ("Ameerpet Junction", 17.4375, 78.4483, 0),
        ("Punjagutta Junction", 17.4256, 78.4519, 0), ("Somajiguda Circle", 17.4237, 78.4583, 0),
        ("Khairatabad Junction", 17.4121, 78.4624, 1), ("Lakdikapul Junction", 17.4047, 78.4620, 1),
        ("Nampally Junction", 17.3924, 78.4690, 1), ("Abids Circle", 17.3920, 78.4740, 1),
        ("Koti Junction", 17.3850, 78.4867, 1), ("Paradise Circle", 17.4419, 78.4868, 2),
        ("Secunderabad Clock Tower", 17.4399, 78.4983, 2), ("Mehdipatnam Junction", 17.3950, 78.4400, 2),
        ("Jubilee Hills Check Post", 17.4313, 78.4072, 2), ("Tank Bund Junction", 17.4156, 78.4750, 2),
    ]
    for name, lat, lng, p in junctions:
        cur.execute("INSERT INTO junctions (name,lat,lng,police_id) VALUES (%s,%s,%s,%s)", (name, lat, lng, police[p]))
    conn.commit()
    print("Demo data created.")


if __name__ == "__main__":
    conn, cur = create_schema()
    seed(conn, cur)
    conn.close()
    print("\nDemo logins (password for all: {})".format(DEMO_PASSWORD))
    for e in ("admin", "patient", "driver1", "driver2", "driver3", "police1", "police2", "police3", "hospital1", "hospital2"):
        print("  {}@ambusync.com".format(e))
    print("\nChange these passwords before sharing the project publicly.")
