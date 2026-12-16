"""Pure geometry helpers (no database, no network) so they are easy to test."""
import bisect
import json
import math

EARTH_R = 6371000.0
COMPASS = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]


def haversine(lat1, lng1, lat2, lng2):
    """Great-circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(min(1.0, math.sqrt(a)))


def bearing(lat1, lng1, lat2, lng2):
    """Initial bearing in degrees (0 = north, clockwise)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lng2 - lng1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def compass(deg):
    return COMPASS[int((deg + 22.5) // 45) % 8]


class Route:
    """A polyline with cumulative distances, so we can ask 'how far along is this point?'."""

    def __init__(self, coords, distance=None, duration=None):
        self.coords = [(float(a), float(b)) for a, b in coords]
        if len(self.coords) < 2:
            raise ValueError("A route needs at least two points")
        self.cum = [0.0]
        for i in range(1, len(self.coords)):
            a, b = self.coords[i - 1], self.coords[i]
            self.cum.append(self.cum[-1] + haversine(a[0], a[1], b[0], b[1]))
        self.length = self.cum[-1]
        self.distance = float(distance) if distance is not None else self.length
        self.duration = float(duration) if duration is not None else 0.0

    @classmethod
    def from_dict(cls, d):
        return cls(d["coords"], d.get("distance"), d.get("duration"))

    @classmethod
    def from_json(cls, raw):
        return cls.from_dict(json.loads(raw))

    def point_at(self, along_m):
        along_m = min(max(along_m, 0.0), self.length)
        i = bisect.bisect_right(self.cum, along_m) - 1
        i = min(max(i, 0), len(self.coords) - 2)
        seg = self.cum[i + 1] - self.cum[i]
        t = 0.0 if seg <= 0 else (along_m - self.cum[i]) / seg
        a, b = self.coords[i], self.coords[i + 1]
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)

    def bearing_at(self, along_m):
        p1 = self.point_at(along_m - 60)
        p2 = self.point_at(along_m + 60)
        return bearing(p1[0], p1[1], p2[0], p2[1])

    def project(self, lat, lng, from_m=0.0, to_m=None):
        """Snap a point onto the route.

        Returns (along_m, off_route_m, segment_index). Only segments between
        from_m and to_m (distance along the route) are searched.
        """
        n = len(self.coords)
        i0 = max(0, bisect.bisect_left(self.cum, from_m) - 1)
        i0 = min(i0, n - 2)
        ky = 111132.0
        kx = 111320.0 * math.cos(math.radians(lat))
        best = None
        for i in range(i0, n - 1):
            if to_m is not None and self.cum[i] > to_m:
                break
            ax = (self.coords[i][1] - lng) * kx
            ay = (self.coords[i][0] - lat) * ky
            bx = (self.coords[i + 1][1] - lng) * kx
            by = (self.coords[i + 1][0] - lat) * ky
            dx, dy = bx - ax, by - ay
            seg2 = dx * dx + dy * dy
            t = 0.0 if seg2 == 0 else min(1.0, max(0.0, -(ax * dx + ay * dy) / seg2))
            cx, cy = ax + t * dx, ay + t * dy
            off = math.hypot(cx, cy)
            if best is None or off < best[1]:
                along = self.cum[i] + t * (self.cum[i + 1] - self.cum[i])
                best = (along, off, i)
        return best


def junctions_on_route(route, junctions, radius_m, min_along_m=30.0):
    """Which junctions does this route pass? Sorted by distance along the route."""
    lats = [c[0] for c in route.coords]
    lngs = [c[1] for c in route.coords]
    pad = (radius_m / 111000.0) * 1.5
    lo_lat, hi_lat, lo_lng, hi_lng = min(lats) - pad, max(lats) + pad, min(lngs) - pad * 1.5, max(lngs) + pad * 1.5
    hits = []
    for j in junctions:
        if not (lo_lat <= j["lat"] <= hi_lat and lo_lng <= j["lng"] <= hi_lng):
            continue
        along, off, _ = route.project(j["lat"], j["lng"])
        if off <= radius_m and along >= min_along_m:
            hits.append({
                "junction": j,
                "along_m": along,
                "off_m": off,
                "direction": "heading " + compass(route.bearing_at(along)),
            })
    hits.sort(key=lambda h: h["along_m"])
    return hits
