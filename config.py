"""AmbuSync configuration.

Do NOT type your real PostgreSQL password in this file: this file is uploaded to GitHub.
Put your private values in a file called local_settings.py instead (copy local_settings.example.py).
local_settings.py stays on your computer and is never uploaded.
"""
import os
from urllib.parse import urlparse


def _database_url_settings():
    url = os.environ.get("AMBUSYNC_DATABASE_URL")
    if not url:
        return {}
    parsed = urlparse(url)
    return {
        "DB_HOST": parsed.hostname,
        "DB_PORT": parsed.port or 5432,
        "DB_USER": parsed.username,
        "DB_PASSWORD": parsed.password,
        "DB_NAME": parsed.path.lstrip("/") or "ambusync",
    }


class Config:
    # ---- Flask ----
    SECRET_KEY = os.environ.get("AMBUSYNC_SECRET", "change-this-secret-key-before-deploying")
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"

    # ---- PostgreSQL ----
    DB_HOST = os.environ.get("AMBUSYNC_DB_HOST", "localhost")
    DB_PORT = int(os.environ.get("AMBUSYNC_DB_PORT", "5432"))
    DB_USER = os.environ.get("AMBUSYNC_DB_USER", "postgres")
    DB_PASSWORD = os.environ.get("AMBUSYNC_DB_PASSWORD", "")
    DB_NAME = os.environ.get("AMBUSYNC_DB_NAME", "ambusync")
    DB_SSLMODE = os.environ.get("AMBUSYNC_DB_SSLMODE", "prefer")

    # ---- OSRM routing (public demo server; fine for a mini project) ----
    OSRM_URL = os.environ.get("AMBUSYNC_OSRM_URL", "https://router.project-osrm.org")
    OSRM_TIMEOUT_S = 8

    # ---- Map defaults (Hyderabad) ----
    MAP_CENTER = (17.3850, 78.4867)
    MAP_ZOOM = 12

    # ---- Traffic logic ----
    JUNCTION_RADIUS_M = 150       # a junction counts as "on the route" within this distance
    ALERT_DISTANCE_M = 2000       # police are alerted when the ambulance is this close (along the route)
    JUNCTION_PASS_M = 30          # junction is "crossed" once the ambulance is this far beyond it
    OFF_ROUTE_M = 150             # farther than this from the route = off route
    ARRIVAL_RADIUS_M = 500        # how close the ambulance must be to confirm pickup / hospital arrival
    CONGESTION_PENALTY_S = 180    # seconds added to a route for each congested junction on it
    AUTO_DISPATCH = False         # False = drivers see open requests and accept them. True = nearest ambulance is assigned automatically
    ALT_CACHE_TTL_S = 120         # how long a list of alternative routes stays valid


# Allow Neon or another managed provider to supply a standard PostgreSQL URL.
for _name, _value in _database_url_settings().items():
    setattr(Config, _name, _value)

# Private overrides from local_settings.py (ignored by git). Any ALL_CAPS name in it replaces the value above.
try:
    import local_settings as _local
except ImportError:
    _local = None
if _local is not None:
    for _name in dir(_local):
        if _name.isupper() and hasattr(Config, _name):
            setattr(Config, _name, getattr(_local, _name))
