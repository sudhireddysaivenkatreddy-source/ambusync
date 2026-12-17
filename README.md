# AmbuSync - Smart Ambulance Traffic Management System

Real-time ambulance booking, GPS tracking, OSRM route optimization, traffic police junction alerts and hospital notifications.
B.Tech CSE VI Semester Mini Project - Chaitanya (Deemed to be University).

**Technologies:** HTML5, CSS3, JavaScript, Bootstrap 5, Python Flask, PostgreSQL, GPS (browser Geolocation API),
OpenStreetMap, Leaflet.js, OSRM Routing API, WebSockets, Visual Studio Code, GitHub.
(Two small Python helpers are required: `flask-sock` for Flask WebSockets and `psycopg2-binary` as the PostgreSQL driver.)

The interface follows the AMBUSYNC frontend design: landing page, split-card sign in / register pages for each portal,
and sidebar dashboards. `static/css/style.css`, `auth.css` and `dashboard.css` are the design files; `app.css` adds the
live-map, alert and admin styles on top.

---

## 1. Run it on your computer

1. Install Python 3.10+, PostgreSQL 14+ and Visual Studio Code.
2. Open the `ambusync` folder in VS Code and open the terminal (`` Ctrl + ` ``).
3. Create the environment and install packages:
   ```
   python -m venv venv
   venv\Scripts\activate          (Mac/Linux: source venv/bin/activate)
   pip install -r requirements.txt
   ```
4. Make your private settings file: copy `local_settings.example.py`, name the copy `local_settings.py`, and put your PostgreSQL password in it
   (`DB_PASSWORD = "..."`). Do not put the password in `config.py`: `local_settings.py` is never uploaded to GitHub, `config.py` is.
5. Create the PostgreSQL database and tables/demo data:
   ```
   psql -U postgres -c "CREATE DATABASE ambusync;"
   python seed.py
   ```
   **If you ran an older version of this project before**, reset its tables first, otherwise the tables may not match:
   ```
   python seed.py --reset
   ```
   The reset drops and recreates tables in the `public` schema of the configured database.
6. Start the app: `python app.py` and open **http://127.0.0.1:5000**.

Demo accounts (password for all: `Ambu@1234`): `admin@`, `patient@`, `driver1@` to `driver3@`, `police1@` to `police3@`,
`hospital1@`, `hospital2@` - each followed by `ambusync.com`.

Portal addresses: `/citizen/login`, `/driver/login`, `/police/login`, `/hospital/login`, `/admin/login`
(and `/citizen/register`, `/driver/register`, `/police/register`, `/hospital/register`).

## 2. Demo script (about 5 minutes)

Open four tabs in the **same browser**, one per portal. Each portal keeps its own login, so a driver, a police officer, a citizen and the admin can all be signed in at once in different tabs. (To use two accounts of the *same* role at the same time, for example driver1 and driver2, use a second browser or an Incognito window.) Signing out in one tab signs out only that portal.

| Window | Sign in as | What to do |
|---|---|---|
| A | driver1 | Press **Go online** (you must have a position: it starts at its parking spot, or tap the map / use GPS). |
| B | police1 | Press **Go active**. Only officers who are active receive live junction notifications. |
| C | patient | Tap the map near **Ameerpet**, fill the form, **Submit ambulance request**. |
| D | admin | Watch requests, the fleet map (driver positions) and the activity feed. |

1. In window A the request appears under **Incoming requests** (with a sound/notification). Press **Accept**.
2. Window C now shows the assigned ambulance and driver. Press **Start trip** in A, then **Simulate drive** (or **Use device GPS**).
3. C sees the ambulance move live with a countdown; B gets an alert for each junction on the route (**Acknowledge and activate signal priority** turns the simulated signal green); D sees the driver moving.
4. At the patient press **Patient picked up**, simulate again, then **Arrived at hospital**. Sign in as `hospital1` (NIMS) to see the incoming-patient board.
5. Congestion: in B press **Report congestion** on a junction on the route; the driver gets an advisory and can open **Check alternative routes**.

## Traffic police: junctions and the loud alarm
- **Add a junction:** on the police dashboard press **+ Add junction**, tap the map where the junction is (drag the blue pin to fine-tune), name it and save. It is yours immediately.
  If an ambulance is already on its way and the new junction lies ahead of it, the junction is added to that trip straight away and you are alerted.
- **Pick up a free junction:** the **Free junctions you can pick up** list shows junctions nobody is watching (grey dots on the map). Press **Pick up**; if two officers press at once, only the first gets it.
- **Edit or release:** **Edit** renames or moves your junction, **Release** gives it back. While an ambulance is still due to pass a junction it cannot be moved or released (renaming is always allowed).
- **Duplicate guard:** you cannot add a junction within 30 m of an existing one. Each officer can manage up to 60 junctions.
- **Loud alarm:** when you are **active** and an ambulance is approaching one of your junctions, a red banner appears, the tab title flashes, phones vibrate and a loud two-tone siren repeats every few seconds until you press **Acknowledge** (or **Silence** it for that alert). A new approaching ambulance sounds again.
  Press **Test alarm** once to check the sound. Browsers only allow sound after a click, so if you reload the page while active, tap **Enable alarm sound**.
- Limits of a web page: it cannot be louder than your device volume, so turn it up. The page must stay open (screen on, tab not closed) to sound the alarm.

## 3. How accounts are approved
- **Drivers** register with licence number and ambulance ID. The admin must **approve** the ambulance (Admin > Ambulances) before the driver can go online.
- **Hospitals** register with name and address. The admin sets the hospital's map location (Admin > Hospitals) before patients are sent there.
- **Police** accounts see alerts only for junctions the admin assigns to them (Admin > Junctions).
- **Admin** accounts come from the seed or from another admin.

## 4. How it works
- **Dispatch:** by default drivers who are online see open requests (critical first, then nearest) and **accept** one; the first to accept gets it. To assign the nearest ambulance automatically instead, set `AUTO_DISPATCH = True` in `config.py`. The admin can also assign manually.
- **Driver tracking:** the driver's browser GPS (or the simulator) is sent over a WebSocket; the citizen, admin and (after pickup) hospital see the ambulance move live.
- **Routing:** OSRM routes and alternatives; each route is scored = travel time + 3 minutes per junction reported congested.
- **Junction alerts:** junctions within 150 m of the route are found. Police who are **active (on duty)** are alerted when the ambulance is within 2 km along the route; an off-duty officer gets nothing and the admin's activity feed notes it. Junctions are then marked crossed.
- **Signal priority:** software simulation only (it does not control real traffic lights).
- **Hospital notification:** sent at dispatch with a live ETA. Hospitals do not receive the patient's phone number or home address.
- **Real time:** WebSocket at `/ws`. **Security:** hashed passwords, CSRF tokens, role-based access, login attempt limit, same-origin WebSocket check.

## 5. Good to know
- **Maps need internet** (OpenStreetMap tiles, Leaflet and Bootstrap load from the web). If you see a red message on a map, check your connection, ad-blocker or firewall and refresh with `Ctrl + F5`.
- Browser GPS works on `localhost` and https. No GPS? Tap the map to park the ambulance or use **Simulate drive**.
- The public OSRM server needs internet and is for light/demo use. OSRM has no live traffic; congestion comes from police reports.
- Demo coordinates are approximate. Use Admin > Junctions (tap the map) to place junctions exactly on the road.
- This is an academic project. In a real emergency call your local emergency number (India: 108 / 112).
- Change the demo passwords before publishing anything online.

## 6. Files
```
app.py  services.py  geo.py  routing.py  realtime.py  db.py   backend
schema.sql  seed.py                                            database
templates/   static/css/ (style, auth, dashboard, app)   static/js/
tests/   test_flow.py (auto-assign), test_accept.py (accept, tracking, police active), test_multilogin.py, test_junctions.py; run e.g. python tests/test_junctions.py (no internet needed)
```

## 7. GitHub
```
git init
git add .
git commit -m "AmbuSync"
```
Create an empty repo on github.com and run the two lines it shows (`git remote add origin ...`, `git push -u origin main`).
This app needs Python and PostgreSQL, so GitHub Pages / Netlify Drop (static hosting only) cannot run it.
