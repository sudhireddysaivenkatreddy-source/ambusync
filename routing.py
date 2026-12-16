"""OSRM routing + choosing the best route using traffic information."""
import json
import urllib.error
import urllib.request

import geo
from config import Config


class RoutingError(Exception):
    pass


def fetch_routes(points, alternatives=True):
    """points = [(lat, lng), (lat, lng)]. Returns a list of {coords, distance, duration}."""
    path = ";".join("{:.6f},{:.6f}".format(lng, lat) for lat, lng in points)
    url = "{}/route/v1/driving/{}?overview=full&geometries=geojson&steps=false&alternatives={}".format(
        Config.OSRM_URL.rstrip("/"), path, "true" if alternatives else "false")
    req = urllib.request.Request(url, headers={"User-Agent": "AmbuSync-MiniProject/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=Config.OSRM_TIMEOUT_S) as resp:
            data = json.load(resp)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise RoutingError("Routing service unavailable ({})".format(exc))
    if data.get("code") != "Ok" or not data.get("routes"):
        raise RoutingError(data.get("message") or "No route found")
    routes = []
    for rt in data["routes"]:
        coords = [[round(lat, 5), round(lng, 5)] for lng, lat in rt["geometry"]["coordinates"]]
        if len(coords) < 2:
            continue
        routes.append({"coords": coords, "distance": float(rt["distance"]), "duration": float(rt["duration"])})
    if not routes:
        raise RoutingError("No route found")
    return routes


def evaluate(routes, junctions):
    """Score every route: travel time + a penalty for each junction reported as congested."""
    out = []
    for i, rt in enumerate(routes):
        hits = geo.junctions_on_route(geo.Route.from_dict(rt), junctions, Config.JUNCTION_RADIUS_M)
        congested = sum(1 for h in hits if h["junction"]["congested"])
        out.append({
            "index": i,
            "route": rt,
            "hits": hits,
            "congested": congested,
            "score": rt["duration"] + Config.CONGESTION_PENALTY_S * congested,
        })
    return out


def best(evaluated):
    return min(evaluated, key=lambda e: (e["score"], e["index"]))
